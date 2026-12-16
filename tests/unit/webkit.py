def csrf_client(app):
    """Client de test qui présente le jeton CSRF comme le fait la page (récupéré via /api/session)."""
    client = app.test_client()
    token = client.get("/api/session").get_json()["csrf"]
    client.environ_base["HTTP_X_CSRF_TOKEN"] = token
    return client
