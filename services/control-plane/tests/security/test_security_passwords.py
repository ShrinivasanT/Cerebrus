from control_plane.security.passwords import hash_password, needs_rehash, verify_password


def test_hash_and_verify() -> None:
    h = hash_password("correct horse")
    assert h.startswith("$argon2id$")
    assert verify_password(h, "correct horse")


def test_hash_is_salted() -> None:
    assert hash_password("same") != hash_password("same")


def test_wrong_password() -> None:
    assert not verify_password(hash_password("right"), "wrong")


def test_malformed_hash() -> None:
    assert not verify_password("not-a-hash", "x")
    assert not verify_password("", "x")


def test_needs_rehash() -> None:
    assert not needs_rehash(hash_password("x"))
    weak = "$argon2id$v=19$m=8,t=1,p=1$c29tZXNhbHRzb21lc2FsdA$" + "A" * 43
    assert needs_rehash(weak)
    assert needs_rehash("garbage")
