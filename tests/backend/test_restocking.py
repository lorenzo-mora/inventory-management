"""
Tests for restocking API endpoints.
"""
from datetime import datetime

import pytest


TREND_RANK = {"increasing": 0, "stable": 1, "decreasing": 2}


def get_max_budget(client):
    return client.get("/api/restocking/recommendations?budget=0").json()["max_budget"]


class TestRestockingRecommendations:
    """Test suite for the restocking recommendations endpoint."""

    def test_zero_budget_recommends_nothing(self, client):
        """Test that a zero budget returns no items but still reports the max budget."""
        response = client.get("/api/restocking/recommendations?budget=0")
        assert response.status_code == 200

        data = response.json()
        assert data["items"] == []
        assert data["total_cost"] == 0
        assert data["remaining_budget"] == 0
        assert data["max_budget"] > 0

    def test_default_budget_is_zero(self, client):
        """Test that omitting the budget behaves like a zero budget."""
        response = client.get("/api/restocking/recommendations")
        assert response.status_code == 200
        assert response.json()["items"] == []

    def test_negative_budget_rejected(self, client):
        """Test that a negative budget returns 400."""
        response = client.get("/api/restocking/recommendations?budget=-1")
        assert response.status_code == 400
        assert "detail" in response.json()

    def test_recommendation_structure(self, client):
        """Test that recommended items have the expected fields and types."""
        budget = get_max_budget(client)
        data = client.get(f"/api/restocking/recommendations?budget={budget}").json()
        assert len(data["items"]) > 0

        for item in data["items"]:
            assert isinstance(item["sku"], str)
            assert isinstance(item["name"], str)
            assert isinstance(item["category"], str)
            assert item["trend"] in TREND_RANK
            assert isinstance(item["recommended_quantity"], int)
            assert item["recommended_quantity"] > 0
            assert item["unit_cost"] > 0
            assert item["lead_time_days"] > 0

    def test_total_never_exceeds_budget(self, client):
        """Test that the recommended total stays within the budget for a range of budgets."""
        max_budget = get_max_budget(client)

        for budget in [1, 500, 2500, 10000, max_budget / 2, max_budget]:
            data = client.get(f"/api/restocking/recommendations?budget={budget}").json()
            assert data["total_cost"] <= budget
            assert abs(data["total_cost"] - sum(i["line_total"] for i in data["items"])) < 0.01
            assert abs(data["total_cost"] + data["remaining_budget"] - budget) < 0.01

    def test_line_total_calculation(self, client):
        """Test that each line total is quantity times unit cost."""
        budget = get_max_budget(client)
        data = client.get(f"/api/restocking/recommendations?budget={budget}").json()

        for item in data["items"]:
            assert abs(item["line_total"] - item["recommended_quantity"] * item["unit_cost"]) < 0.01

    def test_max_budget_recommends_everything_needed(self, client):
        """Test that a budget equal to max_budget recommends every candidate."""
        max_budget = get_max_budget(client)
        data = client.get(f"/api/restocking/recommendations?budget={max_budget}").json()

        assert abs(data["total_cost"] - max_budget) < 0.01
        assert abs(data["remaining_budget"]) < 0.01

    def test_items_ordered_by_trend_then_demand_growth(self, client):
        """Test that more urgent items come first."""
        budget = get_max_budget(client)
        items = client.get(f"/api/restocking/recommendations?budget={budget}").json()["items"]

        keys = [
            (TREND_RANK[i["trend"]], -(i["forecasted_demand"] - i["current_demand"]))
            for i in items
        ]
        assert keys == sorted(keys)

    def test_item_that_does_not_fit_is_skipped_not_blocking(self, client):
        """Test that a too-expensive item does not stop cheaper, lower-priority items being picked."""
        max_budget = get_max_budget(client)
        full = client.get(f"/api/restocking/recommendations?budget={max_budget}").json()["items"]
        most_urgent = full[0]

        # Budget that cannot afford the most urgent item but can afford something
        budget = most_urgent["line_total"] - 1
        data = client.get(f"/api/restocking/recommendations?budget={budget}").json()

        assert most_urgent["sku"] not in [i["sku"] for i in data["items"]]
        assert len(data["items"]) > 0
        assert data["total_cost"] <= budget

    def test_well_stocked_item_not_recommended(self, client):
        """Test that an item whose stock covers the forecast is not recommended."""
        # PSU-501 forecasts 252 units and inventory holds more than that
        budget = get_max_budget(client)
        items = client.get(f"/api/restocking/recommendations?budget={budget}").json()["items"]
        assert "PSU-501" not in [i["sku"] for i in items]

    def test_lead_time_matches_category(self, client):
        """Test that lead time depends on the item category."""
        budget = get_max_budget(client)
        items = client.get(f"/api/restocking/recommendations?budget={budget}").json()["items"]

        by_category = {}
        for item in items:
            by_category.setdefault(item["category"], set()).add(item["lead_time_days"])

        # One lead time per category, and more than one distinct lead time overall
        assert all(len(days) == 1 for days in by_category.values())
        assert len({d for days in by_category.values() for d in days}) > 1


class TestRestockingOrders:
    """Test suite for submitting and listing restocking orders."""

    def get_recommended_lines(self, client):
        budget = get_max_budget(client)
        items = client.get(f"/api/restocking/recommendations?budget={budget}").json()["items"]
        return items

    def test_list_empty_initially(self, client):
        """Test that there are no submitted orders before any are placed."""
        response = client.get("/api/restocking/orders")
        assert response.status_code == 200
        assert response.json() == []

    def test_create_order(self, client):
        """Test submitting an order returns 201 with correct totals and lead time."""
        items = self.get_recommended_lines(client)[:2]
        payload = {"items": [{"sku": i["sku"], "quantity": i["recommended_quantity"]} for i in items]}

        response = client.post("/api/restocking/orders", json=payload)
        assert response.status_code == 201

        order = response.json()
        assert order["order_number"] == "RST-0001"
        assert order["status"] == "Submitted"
        assert len(order["items"]) == 2

        expected_total = sum(i["line_total"] for i in items)
        assert abs(order["total_value"] - expected_total) < 0.01

        # The order takes as long as its slowest item
        assert order["lead_time_days"] == max(i["lead_time_days"] for i in items)

        order_date = datetime.fromisoformat(order["order_date"])
        expected_delivery = datetime.fromisoformat(order["expected_delivery"])
        assert (expected_delivery - order_date).days == order["lead_time_days"]

    def test_create_order_uses_server_prices(self, client):
        """Test that prices come from the server, not the client."""
        item = self.get_recommended_lines(client)[0]
        payload = {"items": [{"sku": item["sku"], "quantity": 10, "unit_cost": 0.01}]}

        order = client.post("/api/restocking/orders", json=payload).json()
        assert order["items"][0]["unit_cost"] == item["unit_cost"]
        assert abs(order["total_value"] - 10 * item["unit_cost"]) < 0.01

    def test_created_order_is_listed_newest_first(self, client):
        """Test that submitted orders are listed with the newest first."""
        item = self.get_recommended_lines(client)[0]
        payload = {"items": [{"sku": item["sku"], "quantity": 5}]}

        client.post("/api/restocking/orders", json=payload)
        client.post("/api/restocking/orders", json=payload)

        data = client.get("/api/restocking/orders").json()
        assert [o["order_number"] for o in data] == ["RST-0002", "RST-0001"]

    def test_submitted_order_does_not_change_main_orders(self, client):
        """Test that restocking orders stay out of the main orders list and dashboard."""
        before_orders = len(client.get("/api/orders").json())
        before_summary = client.get("/api/dashboard/summary").json()

        item = self.get_recommended_lines(client)[0]
        client.post("/api/restocking/orders", json={"items": [{"sku": item["sku"], "quantity": 5}]})

        assert len(client.get("/api/orders").json()) == before_orders
        assert client.get("/api/dashboard/summary").json() == before_summary

    def test_create_order_empty_items(self, client):
        """Test that an order with no items is rejected."""
        response = client.post("/api/restocking/orders", json={"items": []})
        assert response.status_code == 400
        assert "detail" in response.json()

    @pytest.mark.parametrize("quantity", [0, -5])
    def test_create_order_invalid_quantity(self, client, quantity):
        """Test that zero or negative quantities are rejected."""
        item = self.get_recommended_lines(client)[0]
        response = client.post(
            "/api/restocking/orders",
            json={"items": [{"sku": item["sku"], "quantity": quantity}]},
        )
        assert response.status_code == 400
        assert client.get("/api/restocking/orders").json() == []

    def test_create_order_unknown_sku(self, client):
        """Test that an unknown SKU is rejected."""
        response = client.post(
            "/api/restocking/orders",
            json={"items": [{"sku": "NOPE-999", "quantity": 1}]},
        )
        assert response.status_code == 400
        assert "unknown" in response.json()["detail"].lower()

    def test_create_order_duplicate_sku(self, client):
        """Test that the same SKU twice in one order is rejected."""
        item = self.get_recommended_lines(client)[0]
        line = {"sku": item["sku"], "quantity": 1}
        response = client.post("/api/restocking/orders", json={"items": [line, line]})
        assert response.status_code == 400

    def test_create_order_malformed_body(self, client):
        """Test that a malformed body returns a validation error."""
        response = client.post("/api/restocking/orders", json={"items": [{"sku": "WDG-001"}]})
        assert response.status_code == 422
