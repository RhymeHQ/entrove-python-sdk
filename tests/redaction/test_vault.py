import pickle
from datetime import date
from pathlib import Path

import pytest

from entrove.redaction import Vault, VaultError
from entrove.redaction._mask import VALIDATORS
from entrove.redaction._vault import _NAMES, _year

SPEC = Path(__file__).parents[2] / "examples/redaction/agentic_cs.json"
KNOWN = {"name": ["Jane Doe"]}


def _is_name(dummy: str) -> bool:
    return all(part in _NAMES for part in dummy.split())


@pytest.mark.parametrize(
    ("before", "value", "after", "fits"),
    [
        ("Card ", "4111 1111 1111 1111", " declined", VALIDATORS["luhn"]),
        ("Refund to ", "DK50 0040 0440 1162 43", ".", lambda d: VALIDATORS["mod97"](d[4:] + d[:4])),
        ("Mit CPR er ", "010190-1234", " tak", VALIDATORS["dk_cpr"]),  # a spec shape's validator
        ("Call me on ", "07911 123456", " today", lambda d: d.startswith("07700 900")),  # Ofcom's drama range
        ("Mail ", "jane.doe@gmail.com", " now", lambda d: d.endswith((".org", ".net", ".com")) and "@example." in d),
        ("Kind regards,\n", "Jane Doe", "", _is_name),  # a known name, from the synthetic list
    ],
    ids=["card", "iban", "cpr", "phone", "email", "name"],
)
def test_a_dummy_keeps_the_shape_and_swaps_back(before, value, after, fits):
    vault = Vault(SPEC, KNOWN, secret=b"run")
    encoded = vault.encode(before + value + after)
    dummy = encoded[len(before) : len(encoded) - len(after)]

    assert encoded == before + dummy + after and dummy != value and fits(dummy)
    # The same value gets the same dummy all run, and a vault made the same way gives the same one.
    assert (
        vault.encode(f"{value}!") == f"{dummy}!"
        and Vault(SPEC, KNOWN, secret=b"run").encode(before + value + after) == encoded
    )
    assert vault.decode(encoded) == before + value + after
    assert "[" in vault.placeholders(encoded) and value not in vault.placeholders(encoded)
    # Values stay in memory: not in a repr, and the vault can't be pickled.
    assert value not in repr(vault)
    with pytest.raises(TypeError):
        pickle.dumps(vault)


def test_decode_tolerates_how_the_model_writes_a_dummy_and_refuses_values_it_never_had():
    vault = Vault(SPEC, KNOWN, secret=b"run")
    encoded = vault.encode("From Jane Doe: card 4111 1111 1111 1111.")
    first, card = encoded.split()[1], encoded.split(": card ")[1].rstrip(".")

    assert vault.decode(f"HI {first.upper()}, {first}'s card {card.replace(' ', '')}") == (
        "HI JANE, Jane's card 4111 1111 1111 1111"
    )
    # A dummy right after an escaped newline, as in a JSON tool result, and a genitive without an apostrophe.
    escaped = vault.encode('{"note": "Janes kort.\\nRegards,\\nJane Doe"}')
    assert "Jane" not in escaped and vault.decode(escaped) == '{"note": "Janes kort.\\nRegards,\\nJane Doe"}'
    # A date of birth the model parsed from its dummy, in the order the dummy was written: day first, two-digit year.
    born = vault.encode("Date of birth: 05/03/95.").split(": ")[1].rstrip(".")
    day, month, year = (int(g) for g in born.split("/"))
    assert vault.decode_date(date(_year(year), month, day)) == date(1995, 3, 5)
    with pytest.raises(VaultError) as refused:
        vault.decode("Write to someone.else@gmail.com")
    assert "someone" not in str(refused.value)
