import asyncio
from fastapi.testclient import TestClient
from main import app
from database import get_db

client = TestClient(app)

def test_search():
    print("\n--- Testing Standard Search ---")
    res = client.get("/api/reviews/search?q=a&mode=standard")
    print("Standard search status:", res.status_code)
    if res.status_code == 200:
        data = res.json()
        print("Standard Search Mode:", data.get("mode"))
        print("Total results:", data.get("total"))

    print("\n--- Testing AI Search ---")
    res = client.get("/api/reviews/search?q=action&mode=ai")
    print("AI search status:", res.status_code)
    if res.status_code == 200:
        data = res.json()
        print("AI Search Mode:", data.get("mode"))
        print("Total results:", data.get("total"))

if __name__ == '__main__':
    test_search()
