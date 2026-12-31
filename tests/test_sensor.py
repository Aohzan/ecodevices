"""Tests of the sensors of the GCE Eco-Devices integration."""

from datetime import timedelta
from typing import Any
from unittest.mock import MagicMock

from freezegun.api import FrozenDateTimeFactory
from pyecodevices import EcoDevicesCannotConnectError
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    mock_restore_cache,
    mock_restore_cache_with_extra_data,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from custom_components.ecodevices.const import (
    CONF_C1_TOTAL_UNIT_OF_MEASUREMENT,
    CONF_T2_TYPE,
    DOMAIN,
)
from homeassistant.const import (
    ATTR_UNIT_OF_MEASUREMENT,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .conftest import DEVICE_DATA, ENTRY_DATA


@pytest.mark.parametrize("platform", [Platform.BINARY_SENSOR, Platform.SENSOR])
async def test_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
    mock_ecodevices: MagicMock,
    platform: Platform,
) -> None:
    """Test the entities and their states."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr("custom_components.ecodevices.PLATFORMS", [platform])
        mock_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


async def test_off_peak_binary_sensor_per_input(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_ecodevices: MagicMock,
) -> None:
    """Test an input with the base rate has no off-peak binary sensor.

    The older versions created it when the other input had off-peak hours.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=ENTRY_DATA | {CONF_T2_TYPE: "base"},
        version=2,
    )
    entry.add_to_hass(hass)
    entity_registry.async_get_or_create(
        Platform.BINARY_SENSOR,
        DOMAIN,
        "ecodevices_00_04_a3_00_00_01_binary_sensor_2_ptec",
        config_entry=entry,
        suggested_object_id="eco_devices_192_168_1_10_80_teleinfo_2_heures_creuses",
    )
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    binary_sensors = [
        entity.unique_id
        for entity in er.async_entries_for_config_entry(entity_registry, entry.entry_id)
        if entity.domain == Platform.BINARY_SENSOR
    ]
    assert binary_sensors == ["ecodevices_00_04_a3_00_00_01_binary_sensor_1_ptec"]


METER_TOTAL = "sensor.eco_devices_192_168_1_10_80_meter_1_total"


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Set up the entry."""
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _poll(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_ecodevices: MagicMock,
    count0: str,
) -> str:
    """Return the state of the meter 1 total after an update with this index."""
    mock_ecodevices.global_get.return_value = DEVICE_DATA | {"count0": count0}
    freezer.tick(10)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    return hass.states.get(METER_TOTAL).state


async def test_lower_total_glitch_ignored(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    mock_config_entry: MockConfigEntry,
    mock_ecodevices: MagicMock,
) -> None:
    """Test a total lower than the previous one on a few updates is ignored."""
    await _setup(hass, mock_config_entry)
    assert hass.states.get(METER_TOTAL).state == "1234.567"

    assert await _poll(hass, freezer, mock_ecodevices, "1000") == STATE_UNKNOWN
    assert await _poll(hass, freezer, mock_ecodevices, "1000") == STATE_UNKNOWN
    assert await _poll(hass, freezer, mock_ecodevices, "1300000") == "1300.0"
    # A new episode needs to be confirmed again
    assert await _poll(hass, freezer, mock_ecodevices, "1000") == STATE_UNKNOWN
    assert await _poll(hass, freezer, mock_ecodevices, "1000") == STATE_UNKNOWN
    assert await _poll(hass, freezer, mock_ecodevices, "1300001") == "1300.001"
    # Logged once per episode
    assert caplog.text.count("lower than the previous one") == 2


async def test_lower_total_confirmed_accepted(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    mock_config_entry: MockConfigEntry,
    mock_ecodevices: MagicMock,
) -> None:
    """Test a reset of the index is accepted once confirmed on 3 updates."""
    await _setup(hass, mock_config_entry)

    assert await _poll(hass, freezer, mock_ecodevices, "1000") == STATE_UNKNOWN
    # A total equal to 0 is ignored and doesn't confirm the reset
    assert await _poll(hass, freezer, mock_ecodevices, "0") == STATE_UNKNOWN
    assert await _poll(hass, freezer, mock_ecodevices, "1500") == STATE_UNKNOWN
    assert await _poll(hass, freezer, mock_ecodevices, "2000") == "2.0"
    assert await _poll(hass, freezer, mock_ecodevices, "2500") == "2.5"
    assert caplog.text.count("lower than the previous one") == 2
    assert "accepted as a reset of the index" in caplog.text


async def test_failed_update_does_not_confirm_reset(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_ecodevices: MagicMock,
) -> None:
    """Test the failed updates don't count the previous data again."""
    await _setup(hass, mock_config_entry)
    assert await _poll(hass, freezer, mock_ecodevices, "1000") == STATE_UNKNOWN

    mock_ecodevices.global_get.side_effect = EcoDevicesCannotConnectError
    for _ in range(3):
        freezer.tick(10)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    assert hass.states.get(METER_TOTAL).state == STATE_UNAVAILABLE

    mock_ecodevices.global_get.side_effect = None
    assert await _poll(hass, freezer, mock_ecodevices, "1000") == STATE_UNKNOWN


@pytest.mark.parametrize(
    ("state", "extra_data"),
    [
        # Stored by this version
        (
            STATE_UNKNOWN,
            {
                "native_value": None,
                "native_unit_of_measurement": "m³",
                "last_total": 2000.0,
            },
        ),
        # Stored by the previous versions
        ("2000.0", {"native_value": 2000.0, "native_unit_of_measurement": "m³"}),
        ("2000.0", None),
    ],
)
async def test_restored_total(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_ecodevices: MagicMock,
    state: str,
    extra_data: dict[str, Any] | None,
) -> None:
    """Test a total lower than the restored one is ignored."""
    if extra_data is None:
        mock_restore_cache(hass, [State(METER_TOTAL, state)])
    else:
        mock_restore_cache_with_extra_data(
            hass, [(State(METER_TOTAL, state), extra_data)]
        )
    await _setup(hass, mock_config_entry)

    assert hass.states.get(METER_TOTAL).state == STATE_UNKNOWN
    assert await _poll(hass, freezer, mock_ecodevices, "2000001") == "2000.001"


async def test_restart_after_ignored_total(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_ecodevices: MagicMock,
) -> None:
    """Test the last accepted total is kept after a restart with an ignored one."""
    await _setup(hass, mock_config_entry)
    assert await _poll(hass, freezer, mock_ecodevices, "1000") == STATE_UNKNOWN

    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(METER_TOTAL).state == STATE_UNKNOWN

    assert await _poll(hass, freezer, mock_ecodevices, "1000") == STATE_UNKNOWN
    assert await _poll(hass, freezer, mock_ecodevices, "1000") == "1.0"


TELEINFO_POWER = "sensor.eco_devices_192_168_1_10_80_teleinfo_2"
TELEINFO_TOTAL = "sensor.eco_devices_192_168_1_10_80_teleinfo_2_total"
CORRUPTED_DATA = DEVICE_DATA | {"T2_PAPP": "0\ufffd80", "T2_HCHC": "50\ufffd0"}


async def test_corrupted_values_ignored(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    mock_config_entry: MockConfigEntry,
    mock_ecodevices: MagicMock,
) -> None:
    """Test the values which aren't numbers are ignored, from the setup on.

    pyecodevices replaces the invalid bytes of a corrupted teleinfo frame.
    """
    mock_ecodevices.global_get.return_value = CORRUPTED_DATA
    await _setup(hass, mock_config_entry)
    assert hass.states.get(TELEINFO_POWER).state == STATE_UNKNOWN
    assert hass.states.get(TELEINFO_TOTAL).state == STATE_UNKNOWN

    for data, power, total in (
        (DEVICE_DATA, "780", "12000.0"),
        (CORRUPTED_DATA, STATE_UNKNOWN, STATE_UNKNOWN),
        (DEVICE_DATA | {"T2_HCHC": None}, "780", STATE_UNKNOWN),
        (DEVICE_DATA, "780", "12000.0"),
    ):
        mock_ecodevices.global_get.return_value = data
        freezer.tick(10)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert hass.states.get(TELEINFO_POWER).state == power
        assert hass.states.get(TELEINFO_TOTAL).state == total
    assert "Traceback" not in caplog.text


@pytest.mark.parametrize(
    ("ptec", "demain", "color", "tomorrow_color"),
    [
        ("HPJB", "BLEU", "🔵", "🔵"),
        ("HCJW", "BLAN", "⚪", "⚪"),
        ("HPJR", "ROUG", "🔴", "🔴"),
        ("HCJB", "----", "🔵", "❓"),
        (None, None, "❓", "❓"),
    ],
)
async def test_tempo_colors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_ecodevices: MagicMock,
    ptec: str | None,
    demain: str | None,
    color: str,
    tomorrow_color: str,
) -> None:
    """Test the Tempo colors of today and tomorrow."""
    mock_ecodevices.global_get.return_value = DEVICE_DATA | {
        "T1_PTEC": ptec,
        "T1_DEMAIN": demain,
    }
    await _setup(hass, mock_config_entry)

    assert (
        hass.states.get(
            "sensor.eco_devices_192_168_1_10_80_teleinfo_1_tempo_color"
        ).state
    ) == color
    assert (
        hass.states.get(
            "sensor.eco_devices_192_168_1_10_80_teleinfo_1_tempo_color_tomorrow"
        ).state
    ) == tomorrow_color


@pytest.mark.parametrize(
    ("total_unit", "expected_unit"),
    [(None, "m³"), ("L", "L")],
)
async def test_meter_total_unit(
    hass: HomeAssistant,
    mock_ecodevices: MagicMock,
    total_unit: str | None,
    expected_unit: str,
) -> None:
    """Test the total of a meter has the unit of the meter when it's cleared."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=ENTRY_DATA,
        options={CONF_C1_TOTAL_UNIT_OF_MEASUREMENT: total_unit},
        version=2,
    )
    await _setup(hass, entry)

    assert (
        hass.states.get(METER_TOTAL).attributes[ATTR_UNIT_OF_MEASUREMENT]
        == expected_unit
    )


async def test_unique_ids(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_config_entry: MockConfigEntry,
    mock_ecodevices: MagicMock,
) -> None:
    """Test the unique IDs are the ones of the previous versions."""
    await _setup(hass, mock_config_entry)

    assert sorted(
        entity.unique_id
        for entity in er.async_entries_for_config_entry(
            entity_registry, mock_config_entry.entry_id
        )
    ) == sorted(
        f"ecodevices_00_04_a3_00_00_01_{suffix}"
        for suffix in (
            "binary_sensor_1_ptec",
            "binary_sensor_2_ptec",
            "sensor_t1",
            "sensor_t1_total",
            "sensor_t1_bbrhcjb",
            "sensor_t1_bbrhpjb",
            "sensor_t1_bbrhcjw",
            "sensor_t1_bbrhpjw",
            "sensor_t1_bbrhcjr",
            "sensor_t1_bbrhpjr",
            "sensor_t1_ptec",
            "sensor_t1_demain",
            "sensor_t2",
            "sensor_t2_total",
            "sensor_t2_total_hc",
            "sensor_t2_total_hp",
            "sensor_c1",
            "sensor_c1_daily",
            "sensor_c1_total",
        )
    )


TELEINFO_HC_TOTAL = "sensor.eco_devices_192_168_1_10_80_teleinfo_2_hc_total"


async def _poll_teleinfo(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_ecodevices: MagicMock,
    hchc: str,
) -> str:
    """Return the state of the teleinfo 2 HC total after an update with this index."""
    mock_ecodevices.global_get.return_value = DEVICE_DATA | {"T2_HCHC": hchc}
    freezer.tick(10)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    return hass.states.get(TELEINFO_HC_TOTAL).state


async def test_teleinfo_corrupted_digit_ignored(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    mock_config_entry: MockConfigEntry,
    mock_ecodevices: MagicMock,
) -> None:
    """Test a teleinfo total rising faster than a meter can count is ignored.

    A wrong digit in a frame corrupted on the TIC line gives such a total.
    """
    await _setup(hass, mock_config_entry)
    assert hass.states.get(TELEINFO_HC_TOTAL).state == "5000.0"

    # 10 s at 72 kW at most allow 200 Wh: 5150 is plausible, 85150 is not
    assert await _poll_teleinfo(hass, freezer, mock_ecodevices, "5150") == "5150.0"
    assert (
        await _poll_teleinfo(hass, freezer, mock_ecodevices, "85150") == STATE_UNKNOWN
    )
    assert await _poll_teleinfo(hass, freezer, mock_ecodevices, "5160") == "5160.0"
    assert "too high after the previous one" in caplog.text


async def test_teleinfo_high_total_confirmed_accepted(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    mock_config_entry: MockConfigEntry,
    mock_ecodevices: MagicMock,
) -> None:
    """Test a high teleinfo total is accepted once confirmed on 3 updates."""
    await _setup(hass, mock_config_entry)

    assert (
        await _poll_teleinfo(hass, freezer, mock_ecodevices, "90000") == STATE_UNKNOWN
    )
    assert (
        await _poll_teleinfo(hass, freezer, mock_ecodevices, "90010") == STATE_UNKNOWN
    )
    assert await _poll_teleinfo(hass, freezer, mock_ecodevices, "90020") == "90020.0"
    assert await _poll_teleinfo(hass, freezer, mock_ecodevices, "90030") == "90030.0"
    assert "accepted as it's confirmed on 3 updates" in caplog.text


@pytest.mark.parametrize(
    ("updated_hours", "accepted_hours", "index", "expected_state"),
    [
        # 72 kW at most allow 72000 Wh in one hour
        (1, 1, "6500", "6500.0"),
        (1, 1, "85000", STATE_UNKNOWN),
        # The state of an unused index isn't updated
        (720, 1, "6500", "6500.0"),
        (720, 1, "85000", STATE_UNKNOWN),
        # Stored by the previous versions
        (1, None, "6500", "6500.0"),
        (1, None, "85000", STATE_UNKNOWN),
    ],
)
async def test_teleinfo_increase_while_stopped(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    mock_config_entry: MockConfigEntry,
    mock_ecodevices: MagicMock,
    updated_hours: int,
    accepted_hours: int | None,
    index: str,
    expected_state: str,
) -> None:
    """Test the time Home Assistant was stopped counts in the plausible increase."""
    now = dt_util.utcnow()
    state = State(
        TELEINFO_HC_TOTAL, "5000.0", last_updated=now - timedelta(hours=updated_hours)
    )
    extra_data: dict[str, Any] = {
        "native_value": 5000.0,
        "native_unit_of_measurement": "Wh",
        "last_total": 5000.0,
    }
    if accepted_hours is not None:
        accepted_at = now - timedelta(hours=accepted_hours)
        extra_data["last_accepted_at"] = accepted_at.isoformat()
    mock_restore_cache_with_extra_data(hass, [(state, extra_data)])
    mock_ecodevices.global_get.return_value = DEVICE_DATA | {"T2_HCHC": index}
    await _setup(hass, mock_config_entry)

    assert hass.states.get(TELEINFO_HC_TOTAL).state == expected_state
    assert ("too high after the previous one" in caplog.text) is (
        expected_state == STATE_UNKNOWN
    )


async def test_teleinfo_accepted_time_stored(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_ecodevices: MagicMock,
) -> None:
    """Test the time of the last accepted total is kept after a reload."""
    await _setup(hass, mock_config_entry)
    # The same total is accepted again, without an update of the state
    freezer.tick(timedelta(days=30))
    assert await _poll_teleinfo(hass, freezer, mock_ecodevices, "5000") == "5000.0"

    mock_ecodevices.global_get.return_value = DEVICE_DATA | {"T2_HCHC": "85000"}
    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(TELEINFO_HC_TOTAL).state == STATE_UNKNOWN


async def test_meter_total_any_increase_accepted(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_ecodevices: MagicMock,
) -> None:
    """Test the meter totals, counted from pulses, accept any increase."""
    await _setup(hass, mock_config_entry)

    assert await _poll(hass, freezer, mock_ecodevices, "9999999") == "9999.999"
