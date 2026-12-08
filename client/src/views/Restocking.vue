<template>
  <div class="restocking">
    <div class="page-header">
      <h2>{{ t('restocking.title') }}</h2>
      <p>{{ t('restocking.description') }}</p>
    </div>

    <div v-if="loading" class="loading">{{ t('common.loading') }}</div>
    <div v-else-if="error" class="error">{{ error }}</div>
    <div v-else>
      <div v-if="lastOrder" class="success-banner" role="status">
        <span>
          {{ t('restocking.orderPlaced', {
            orderNumber: lastOrder.order_number,
            date: formatDate(lastOrder.expected_delivery)
          }) }}
        </span>
        <router-link to="/orders" class="banner-link">{{ t('restocking.viewInOrders') }}</router-link>
      </div>
      <div v-if="orderError" class="error" role="alert">{{ orderError }}</div>

      <div class="card budget-card">
        <div class="budget-header">
          <label class="budget-label" for="budget-slider">{{ t('restocking.budget') }}</label>
          <span class="budget-value">{{ formatMoney(budget) }}</span>
        </div>
        <input
          id="budget-slider"
          type="range"
          class="budget-slider"
          min="0"
          :max="sliderMax"
          :step="step"
          :value="budget"
          :style="{ '--fill': sliderFill + '%' }"
          :disabled="submitting || sliderMax === 0"
          @input="onBudgetInput"
        />
        <div class="slider-scale">
          <span>{{ formatMoney(0) }}</span>
          <span>{{ formatMoney(sliderMax) }}</span>
        </div>
        <p class="budget-help">{{ t('restocking.budgetHelp') }}</p>
      </div>

      <div class="stats-grid">
        <div class="stat-card">
          <div class="stat-label">{{ t('restocking.budget') }}</div>
          <div class="stat-value">{{ formatMoney(appliedBudget) }}</div>
        </div>
        <div class="stat-card info">
          <div class="stat-label">{{ t('restocking.selectedTotal') }}</div>
          <div class="stat-value">{{ formatMoney(selectedTotal) }}</div>
        </div>
        <div class="stat-card" :class="remaining < 0 ? 'danger' : 'success'">
          <div class="stat-label">{{ t('restocking.remaining') }}</div>
          <div class="stat-value">{{ formatMoney(remaining) }}</div>
        </div>
      </div>

      <div class="card">
        <div class="card-header">
          <h3 class="card-title">{{ t('restocking.recommendedItems') }} ({{ items.length }})</h3>
          <button
            type="button"
            class="place-order-button"
            :disabled="!canPlaceOrder"
            @click="placeOrder"
          >
            {{ submitting ? t('restocking.placingOrder') : t('restocking.placeOrder') }}
          </button>
        </div>

        <div v-if="refreshError" class="error">{{ refreshError }}</div>

        <div v-if="items.length === 0" class="empty-state">
          {{ t('restocking.noRecommendations') }}
        </div>
        <div v-else class="table-container" :class="{ refreshing }">
          <table>
            <thead>
              <tr>
                <th class="col-check">
                  <input
                    type="checkbox"
                    :checked="allSelected"
                    :indeterminate.prop="someSelected"
                    :aria-label="t('restocking.selectAll')"
                    :disabled="submitting"
                    @change="toggleAll"
                  />
                </th>
                <th>{{ t('restocking.table.sku') }}</th>
                <th>{{ t('restocking.table.itemName') }}</th>
                <th>{{ t('restocking.table.category') }}</th>
                <th>{{ t('restocking.table.trend') }}</th>
                <th class="num">{{ t('restocking.table.quantity') }}</th>
                <th class="num">{{ t('restocking.table.unitCost') }}</th>
                <th class="num">{{ t('restocking.table.lineTotal') }}</th>
                <th>{{ t('restocking.table.leadTime') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="item in items" :key="item.sku">
                <td class="col-check">
                  <input
                    type="checkbox"
                    :checked="isSelected(item.sku)"
                    :aria-label="item.name"
                    :disabled="submitting"
                    @change="toggleItem(item.sku)"
                  />
                </td>
                <td><strong>{{ item.sku }}</strong></td>
                <td>{{ translateProductName(item.name) }}</td>
                <td>{{ translateCategory(item.category) }}</td>
                <td>
                  <span :class="['badge', item.trend]">
                    {{ t(`trends.${item.trend}`) }}
                  </span>
                </td>
                <td class="num">{{ item.recommended_quantity.toLocaleString() }}</td>
                <td class="num">{{ formatMoney(item.unit_cost, 2) }}</td>
                <td class="num"><strong>{{ formatMoney(item.line_total, 2) }}</strong></td>
                <td>{{ t('common.days', { count: item.lead_time_days }) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>
  </div>
</template>

<script>
import { ref, computed, onMounted, onBeforeUnmount } from 'vue'
import { api } from '../api'
import { useI18n } from '../composables/useI18n'
import { formatCurrencyWithDecimals } from '../utils/currency'

const DEBOUNCE_MS = 250

// Backend category names -> locale keys under `categories`
const CATEGORY_KEYS = {
  'circuit boards': 'circuitBoards',
  'sensors': 'sensors',
  'actuators': 'actuators',
  'controllers': 'controllers',
  'power supplies': 'powerSupplies'
}

export default {
  name: 'Restocking',
  setup() {
    const { t, currentCurrency, currentLocale, translateProductName } = useI18n()

    const loading = ref(true)
    const error = ref(null)
    const refreshError = ref(null)
    const orderError = ref(null)
    const lastOrder = ref(null)

    // All money values stay in USD internally; only formatting converts to the display currency
    const maxBudget = ref(0)
    const budget = ref(0)
    const appliedBudget = ref(0)
    const items = ref([])
    const selectedSkus = ref([])
    const refreshing = ref(false)
    const submitting = ref(false)

    let requestSeq = 0
    let debounceTimer = null

    const step = computed(() => {
      if (maxBudget.value >= 10000) return 500
      if (maxBudget.value >= 1000) return 50
      return 1
    })

    // Round the maximum up to a whole step: a range input can only land on
    // min + n * step, so an unrounded max could leave "restock everything" unreachable.
    const sliderMax = computed(() => Math.ceil(maxBudget.value / step.value) * step.value)

    const sliderFill = computed(() => {
      return sliderMax.value > 0 ? (budget.value / sliderMax.value) * 100 : 0
    })

    const selectedSet = computed(() => new Set(selectedSkus.value))
    const selectedItems = computed(() => items.value.filter(i => selectedSet.value.has(i.sku)))
    const allSelected = computed(() => items.value.length > 0 && selectedItems.value.length === items.value.length)
    const someSelected = computed(() => selectedItems.value.length > 0 && !allSelected.value)

    // Rounded to cents so summing many decimal line totals does not show float noise
    const selectedTotal = computed(() => {
      const sum = selectedItems.value.reduce((total, i) => total + i.line_total, 0)
      return Math.round(sum * 100) / 100
    })

    // Computed from the budget of the loaded rows (appliedBudget), not the live slider value,
    // so the stat cards stay consistent with the table while the slider is still being dragged.
    const remaining = computed(() => Math.round((appliedBudget.value - selectedTotal.value) * 100) / 100)

    // Not allowed while a refresh is pending: the rows on screen would not match the chosen budget.
    const canPlaceOrder = computed(() => {
      return selectedItems.value.length > 0 && !submitting.value && !refreshing.value
    })

    const formatMoney = (amount, decimals = 0) => {
      return formatCurrencyWithDecimals(amount, currentCurrency.value, decimals)
    }

    const translateCategory = (category) => {
      const key = CATEGORY_KEYS[String(category).toLowerCase()]
      return key ? t(`categories.${key}`) : category
    }

    const formatDate = (dateString) => {
      const date = new Date(dateString)
      if (isNaN(date.getTime())) return dateString
      return date.toLocaleDateString(currentLocale.value === 'ja' ? 'ja-JP' : 'en-US', {
        year: 'numeric',
        month: 'short',
        day: 'numeric'
      })
    }

    const getErrorDetail = (err) => {
      const detail = err.response?.data?.detail
      if (typeof detail === 'string') return detail
      // FastAPI validation errors (422) come back as a list of { msg }
      if (Array.isArray(detail)) return detail.map(d => d.msg).join('; ')
      return err.message
    }

    // Fetches recommendations and applies them. Throws on failure, unless the
    // request has been superseded, in which case the result is silently dropped.
    const fetchAndApply = async (amount) => {
      // Every request gets an incrementing sequence number. A slow response for an
      // old budget must not overwrite the result of a newer request, so only the
      // latest request is allowed to write state.
      const seq = ++requestSeq
      refreshing.value = true
      try {
        const data = await api.getRestockingRecommendations(amount)
        if (seq !== requestSeq) return
        items.value = data.items
        appliedBudget.value = data.budget
        // Re-check every returned row: the set of items changes with the budget, so a
        // previous selection (e.g. a manually unchecked SKU) no longer maps to the new list.
        selectedSkus.value = data.items.map(i => i.sku)
      } catch (err) {
        if (seq !== requestSeq) return
        throw err
      } finally {
        if (seq === requestSeq) refreshing.value = false
      }
    }

    const refresh = async (amount) => {
      refreshError.value = null
      try {
        await fetchAndApply(amount)
      } catch (err) {
        refreshError.value = t('restocking.loadError') + ': ' + getErrorDetail(err)
      }
    }

    const loadInitial = async () => {
      try {
        loading.value = true
        error.value = null
        // A zero budget returns no items but still reports max_budget, which sizes the slider
        const probe = await api.getRestockingRecommendations(0)
        maxBudget.value = probe.max_budget
        // Default to about half of the maximum, snapped to the slider step
        budget.value = Math.round(sliderMax.value / 2 / step.value) * step.value
        await fetchAndApply(budget.value)
      } catch (err) {
        error.value = t('restocking.loadError') + ': ' + getErrorDetail(err)
      } finally {
        loading.value = false
      }
    }

    const onBudgetInput = (event) => {
      budget.value = Number(event.target.value)
      // Invalidate any in-flight request right away, so its response can't land
      // between this input and the debounced request below.
      requestSeq++
      refreshing.value = true
      // Debounce: dragging fires an input event per step, wait until it settles
      clearTimeout(debounceTimer)
      debounceTimer = setTimeout(() => {
        debounceTimer = null
        refresh(budget.value)
      }, DEBOUNCE_MS)
    }

    const isSelected = (sku) => selectedSet.value.has(sku)

    const toggleItem = (sku) => {
      selectedSkus.value = isSelected(sku)
        ? selectedSkus.value.filter(s => s !== sku)
        : [...selectedSkus.value, sku]
    }

    const toggleAll = () => {
      selectedSkus.value = allSelected.value ? [] : items.value.map(i => i.sku)
    }

    const placeOrder = async () => {
      if (!canPlaceOrder.value) return
      submitting.value = true
      orderError.value = null
      lastOrder.value = null
      try {
        const order = await api.createRestockingOrder(
          selectedItems.value.map(i => ({ sku: i.sku, quantity: i.recommended_quantity }))
        )
        lastOrder.value = order
        await refresh(budget.value)
      } catch (err) {
        orderError.value = t('restocking.orderError') + ': ' + getErrorDetail(err)
      } finally {
        submitting.value = false
      }
    }

    onMounted(loadInitial)

    onBeforeUnmount(() => {
      clearTimeout(debounceTimer)
    })

    return {
      t,
      loading,
      error,
      refreshError,
      orderError,
      lastOrder,
      budget,
      appliedBudget,
      items,
      refreshing,
      submitting,
      step,
      sliderMax,
      sliderFill,
      allSelected,
      someSelected,
      selectedTotal,
      remaining,
      canPlaceOrder,
      formatMoney,
      formatDate,
      translateCategory,
      translateProductName,
      onBudgetInput,
      isSelected,
      toggleItem,
      toggleAll,
      placeOrder
    }
  }
}
</script>

<style scoped>
.budget-card {
  padding: 1.25rem 1.5rem;
}

.budget-header {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  margin-bottom: 0.875rem;
}

.budget-label {
  color: #64748b;
  font-size: 0.875rem;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.5px;
}

.budget-value {
  font-size: 1.5rem;
  font-weight: 700;
  color: #0f172a;
  letter-spacing: -0.025em;
}

/* Slider: --fill (set inline) paints the filled portion of the track */
.budget-slider {
  -webkit-appearance: none;
  appearance: none;
  width: 100%;
  height: 6px;
  border-radius: 3px;
  background: linear-gradient(to right, #3b82f6 var(--fill, 0%), #e2e8f0 var(--fill, 0%));
  outline: none;
  cursor: pointer;
}

.budget-slider:disabled {
  cursor: not-allowed;
  opacity: 0.6;
}

.budget-slider::-webkit-slider-thumb {
  -webkit-appearance: none;
  appearance: none;
  width: 18px;
  height: 18px;
  border-radius: 50%;
  background: white;
  border: 2px solid #3b82f6;
  transition: box-shadow 0.2s;
}

.budget-slider::-moz-range-track {
  height: 6px;
  border-radius: 3px;
  background: #e2e8f0;
}

.budget-slider::-moz-range-progress {
  height: 6px;
  border-radius: 3px;
  background: #3b82f6;
}

.budget-slider::-moz-range-thumb {
  width: 14px;
  height: 14px;
  border-radius: 50%;
  background: white;
  border: 2px solid #3b82f6;
  transition: box-shadow 0.2s;
}

/* Same focus ring as .filter-select, applied to the thumb */
.budget-slider:focus-visible::-webkit-slider-thumb {
  border-color: #2563eb;
  box-shadow: 0 0 0 3px rgba(59, 130, 246, 0.25);
}

.budget-slider:focus-visible::-moz-range-thumb {
  border-color: #2563eb;
  box-shadow: 0 0 0 3px rgba(59, 130, 246, 0.25);
}

.slider-scale {
  display: flex;
  justify-content: space-between;
  margin-top: 0.5rem;
  font-size: 0.813rem;
  color: #64748b;
}

.budget-help {
  margin-top: 0.75rem;
  font-size: 0.813rem;
  color: #64748b;
}

.success-banner {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 1rem;
  background: #ecfdf5;
  border: 1px solid #a7f3d0;
  color: #065f46;
  padding: 1rem;
  border-radius: 8px;
  margin: 0 0 1.25rem;
  font-size: 0.938rem;
}

.banner-link {
  color: #059669;
  font-weight: 600;
  text-decoration: none;
  white-space: nowrap;
}

.banner-link:hover {
  text-decoration: underline;
}

.place-order-button {
  padding: 0.5rem 1rem;
  border: none;
  border-radius: 6px;
  background: #3b82f6;
  color: white;
  font-size: 0.813rem;
  font-weight: 600;
  cursor: pointer;
  transition: all 0.2s ease;
  white-space: nowrap;
}

.place-order-button:hover:not(:disabled) {
  background: #2563eb;
  transform: translateY(-1px);
  box-shadow: 0 2px 4px rgba(59, 130, 246, 0.3);
}

.place-order-button:focus-visible {
  outline: none;
  box-shadow: 0 0 0 3px rgba(59, 130, 246, 0.3);
}

.place-order-button:disabled {
  background: #cbd5e1;
  color: #64748b;
  cursor: not-allowed;
}

.col-check {
  width: 40px;
}

.col-check input {
  cursor: pointer;
  accent-color: #3b82f6;
}

th.num,
td.num {
  text-align: right;
}

/* Dim the rows while a newer result is on its way */
.table-container {
  transition: opacity 0.15s ease;
}

.table-container.refreshing {
  opacity: 0.55;
}

.empty-state {
  text-align: center;
  padding: 2rem 1rem;
  color: #64748b;
  font-size: 0.938rem;
}
</style>
