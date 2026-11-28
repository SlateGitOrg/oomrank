import pytest

from oomrank.units import (
    format_bytes,
    format_quantity,
    parse_cpu,
    parse_duration,
    parse_memory,
)


def test_parse_memory_binary_and_decimal_suffixes():
    assert parse_memory("512Mi") == 536_870_912
    assert parse_memory("1G") == 1_000_000_000
    assert parse_memory("1.5Gi") == 1_610_612_736
    assert parse_memory("1048576") == 1_048_576
    assert parse_memory("100Mi") == 104_857_600


def test_parse_memory_rounds_up_fractions_of_a_byte():
    assert parse_memory("0.5") == 1


@pytest.mark.parametrize("bad", ["", "Gi", "12Xi", "-1Mi", "1 2"])
def test_parse_memory_rejects_garbage(bad):
    with pytest.raises(ValueError):
        parse_memory(bad)


def test_parse_cpu_to_millicores():
    assert parse_cpu("500m") == 500
    assert parse_cpu("2") == 2000
    assert parse_cpu("0.25") == 250
    with pytest.raises(ValueError):
        parse_cpu("fast")


def test_parse_duration():
    assert parse_duration("1m30s") == 90
    assert parse_duration("2h") == 7200
    assert parse_duration("45") == 45
    with pytest.raises(ValueError):
        parse_duration("soon")


def test_format_helpers():
    assert format_bytes(1_610_612_736) == "1.5GiB"
    assert format_bytes(0) == "0B"
    assert format_bytes(-1_048_576) == "-1.0MiB"
    assert format_quantity(1_073_741_824) == "1Gi"
    assert format_quantity(1500) == "1500"


def test_parse_memory_accepts_exponent_quantities():
    assert parse_memory("129e6") == 129_000_000
    assert parse_memory("1.5e3") == 1500
    assert parse_memory("12E3") == 12_000
    assert parse_memory("1e0") == 1
    assert parse_memory("1E") == 10**18  # a bare E is still the exa suffix
    assert parse_memory("5e-1") == 1  # rounded up like any fraction of a byte
