"""Realistic shop traffic: most visitors browse, some check stats, a few place orders.

Headless example (20 users, 2 new users/s, 10 minutes) against the frontend over Tailscale:
    locust -f tests/load/locustfile.py --host http://100.126.108.27 --headless -u 20 -r 2 -t 10m
"""
import random
from locust import HttpUser, between, task


class Shopper(HttpUser):
    wait_time = between(1, 5)          # think time between clicks, like a real person

    def on_start(self):
        self.client.get("/", name="home")

    @task(10)
    def browse_products(self):
        self.client.get("/api/products", name="products")

    @task(4)
    def view_recent_orders(self):
        self.client.get(f"/api/orders?limit={random.choice([5, 10, 20])}", name="orders")

    @task(2)
    def view_stats(self):
        self.client.get("/api/stats", name="stats")

    @task(1)
    def place_order(self):
        self.client.post("/api/orders", name="create_order",
                         json={"product_id": random.randint(1, 4), "quantity": random.randint(1, 3)})
