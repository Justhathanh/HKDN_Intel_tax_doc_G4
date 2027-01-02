from tests.authz_world import bearer, build_world


def test_ai_assistant_searches_visible_data_and_returns_navigation(api, monkeypatch):
    world = build_world(api)
    async def fake_answer(message, results):
        return "Tôi tìm thấy kết quả phù hợp."

    monkeypatch.setattr("app.ai_api._gemini_answer", fake_answer)
    response = api.post(
        "/ai/chat",
        headers=bearer("admin-1"),
        json={"message": "tìm khách hàng Khach hang A"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["answer"] == "Tôi tìm thấy kết quả phù hợp."
    assert body["results"]
    client_result = next(item for item in body["results"] if item["kind"] == "client")
    assert client_result["route"].startswith("/clients?")
    assert client_result["target_id"] == world["client"]["A"]


def test_ai_assistant_falls_back_when_gemini_key_is_missing(api, monkeypatch):
    build_world(api)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    response = api.post(
        "/ai/chat",
        headers=bearer("admin-1"),
        json={"message": "tìm khách hàng không-tồn-tại-zzzz"},
    )
    assert response.status_code == 200
    assert "không tìm thấy" in response.json()["answer"].lower()


def test_ai_assistant_hides_account_administration_from_non_admin(api, monkeypatch):
    build_world(api)
    monkeypatch.setattr("app.ai_api._gemini_answer", lambda message, results: "not-used")

    response = api.post(
        "/ai/chat",
        headers=bearer("rev-a"),
        json={"message": "tìm tài khoản admin test.admin"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["results"] == []
    assert body["denied_topics"] == ["account_administration"]
    assert "không có quyền" in body["answer"].lower()


def test_ai_assistant_does_not_mix_account_results_into_client_search(api, monkeypatch):
    build_world(api)
    async def fake_answer(message, results):
        return "ok"

    monkeypatch.setattr("app.ai_api._gemini_answer", fake_answer)

    response = api.post(
        "/ai/chat",
        headers=bearer("admin-1"),
        json={"message": "tìm khách hàng a"},
    )
    assert response.status_code == 200
    kinds = {item["kind"] for item in response.json()["results"]}
    assert "client" in kinds
    assert "account" not in kinds
