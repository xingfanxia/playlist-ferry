import base64
import json

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils

from ferry.applemusic import AppleMusic, developer_token


def _raw(part):
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def test_developer_token_is_signed(tmp_path):
    key = ec.generate_private_key(ec.SECP256R1())
    form = serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    (tmp_path / "k.p8").write_bytes(key.private_bytes(serialization.Encoding.PEM, *form))
    head, body, sign = developer_token(tmp_path / "k.p8", "KEY", "TEAM").split(".")
    assert json.loads(_raw(head)) == {"alg": "ES256", "kid": "KEY"}
    assert json.loads(_raw(body))["iss"] == "TEAM"
    sign = _raw(sign)
    der = utils.encode_dss_signature(int.from_bytes(sign[:32], "big"), int.from_bytes(sign[32:], "big"))
    key.public_key().verify(der, f"{head}.{body}".encode(), ec.ECDSA(hashes.SHA256()))


def _song(i, playable=True):
    a = {"name": f"song {i}", "artistName": "someone"} | ({"playParams": {}} if playable else {})
    return {"id": str(i), "attributes": a}


def test_equivalents_prefer_what_can_be_played():
    p = AppleMusic.__new__(AppleMusic)
    p.store = "cn"
    pairs = {"1": [{"id": "10"}, {"id": "11"}], "2": []}
    answer = {"data": [_song(10, False), _song(11)], "meta": {"filters": {"equivalents": pairs}}}
    p.call = lambda *a: answer
    found = p.equivalents(["1", "2"])
    assert found.keys() == {"1"} and found["1"]["id"] == "11"


def test_fill_only_adds_what_is_missing():
    p, there = AppleMusic.__new__(AppleMusic), ["1"]
    p.items = lambda pid: list(there)
    p.call = lambda method, path, body, retry: there.extend(r["id"] for r in body["data"])
    assert p.fill("p.x", ["1", "2", "3"]) == []
    assert there == ["1", "2", "3"]


def test_fill_refuses_another_order():
    p = AppleMusic.__new__(AppleMusic)
    p.items = lambda pid: ["2"]
    with pytest.raises(RuntimeError):
        p.fill("p.x", ["1", "2"])
