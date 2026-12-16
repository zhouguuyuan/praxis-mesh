from praxismesh import intelligence_models as models


def test_file_prefix_matches_exact_serialized_budget(monkeypatch):
    files = {str(i): {"path": f"目录/{i:02}.py", "revision": "a", "language": "python",
                      "analysis": {"symbols": [{"name": '例"\\', "line": i}]}} for i in range(11)}
    region = {"id": "r", "path": "目录", "file_ids": list(files)}
    snippets = {files["0"]["path"]: "😀\n\t"}

    def request(limit):
        return models._sub_request(region, files, {}, snippets, models.SemanticBudget(max_request_bytes=limit))

    full = request(99999).to_dict()
    for count in (1, 9, 10, 11):
        expected = {**full, "payload": {**full["payload"], "files": full["payload"]["files"][:count],
                    "coverage": {"total_files": 11, "provided_files": count, "partial": count < 11}}}
        size = len(models._json(expected))
        assert request(size).to_dict() == expected
        smaller = request(size - 1).payload
        assert smaller["files"] == full["payload"]["files"][:count - 1]
        assert smaller["coverage"] == {"total_files": 11, "provided_files": count - 1, "partial": True}

    encode = models._json
    encoded_requests = []

    def track(value):
        if isinstance(value, dict) and "payload" in value:
            encoded_requests.append(len(value["payload"]["files"]))
        return encode(value)

    monkeypatch.setattr(models, "_json", track)
    assert request(99999).to_dict() == full
    assert encoded_requests == [0]
