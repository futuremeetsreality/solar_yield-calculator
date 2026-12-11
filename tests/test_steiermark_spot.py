"""Steiermark export tariff and Home Assistant accounting regressions."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from custom_components.solar_yield_calculator.accounting import (
    PERIODS,
    PeriodTotals,
    QuarterTotals,
    SolarYieldAccounting,
)
from custom_components.solar_yield_calculator.calculations import effective_epex_price_eur_kwh
from custom_components.solar_yield_calculator.config_flow import (
    SolarYieldCalculatorOptionsFlow,
)


@pytest.mark.parametrize(
    ("raw", "unit", "net"),
    [
        (10, "ct/kWh", 0.08),
        (6, "ct/kWh", 0.048),
        (3, "ct/kWh", 0.018),
        (0, "ct/kWh", -0.012),
        (-3, "ct/kWh", -0.042),
        (-10, "ct/kWh", -0.12),
        (100, "EUR/MWh", 0.08),
        (0.10, "EUR/kWh", 0.08),
    ],
)
def test_spot_fee_uses_absolute_price_and_ignores_fixed_adjustment(raw, unit, net):
    assert effective_epex_price_eur_kwh(raw, unit, -4, steiermark_spot=True) == pytest.approx(net)


def test_updated_contract_minimum_is_used():
    assert effective_epex_price_eur_kwh(
        3, "ct/kWh", 0, steiermark_spot=True, spot_min_fee_ct=1.5
    ) == pytest.approx(0.015)


def _accounting(raw, data=None, options=None):
    a = SolarYieldAccounting.__new__(SolarYieldAccounting)
    a.entry = SimpleNamespace(
        data={
            "epex_price": "sensor.market",
            "epex_unit": "ct/kWh",
            "epex_adjustment": -1,
            "house_load": "sensor.house",
            "grid_import_power": "sensor.import",
            "grid_export_power": "sensor.export",
            "grid_to_battery_energy": "sensor.battery_energy",
            **(data or {}),
        },
        options=options or {},
    )
    a.hass = SimpleNamespace(states={
        "sensor.market": SimpleNamespace(state=str(raw), attributes={}),
        "sensor.export": SimpleNamespace(state="4", attributes={"unit_of_measurement": "kW"}),
    })
    a.current = QuarterTotals()
    a.periods = {period: PeriodTotals(export_revenue_eur=20) for period in PERIODS}
    return a


def test_existing_entry_keeps_fixed_adjustment():
    assert _accounting(10)._epex_price() == pytest.approx(0.09)


def test_options_override_setup_setting():
    assert _accounting(10, {"epex_steiermark_spot": True}, {
        "epex_steiermark_spot": False,
    })._epex_price() == pytest.approx(0.09)


def test_unavailable_price_does_not_apply_fee_to_fake_zero():
    assert _accounting("unavailable", options={"epex_steiermark_spot": True})._epex_price() == 0


def test_two_completed_quarter_segments_use_separate_net_prices():
    a = _accounting(10, options={"epex_steiermark_spot": True})
    a.live = a._read_live_snapshot()
    existing_import_price = a.live.grid_price_eur_kwh
    a._integrate_segment(900, 0)
    assert a.current.export_energy_kwh == 1
    assert a.current.export_revenue_eur == pytest.approx(0.08)
    a.current = QuarterTotals()
    a.hass.states["sensor.market"].state = "-10"
    a.live = a._read_live_snapshot()
    a._integrate_segment(900, 0)
    assert a.live.grid_price_eur_kwh == existing_import_price
    assert a.current.export_revenue_eur == pytest.approx(-0.12)
    assert all(t.export_revenue_eur == 20 for t in a.periods.values())


def test_ha_options_form_defaults_and_submission():
    flow = SolarYieldCalculatorOptionsFlow(SimpleNamespace(data={}, options={}))
    flow.flow_id = "test"
    flow.handler = "solar_yield_calculator"
    form = asyncio.run(flow.async_step_init())
    normalized = form["data_schema"]({})
    assert normalized["epex_steiermark_spot"] is False
    assert normalized["epex_spot_min_fee_ct"] == 1.2
    normalized["epex_steiermark_spot"] = True
    assert asyncio.run(flow.async_step_init(normalized))["data"]["epex_steiermark_spot"] is True

def test_legacy_entry_can_start_without_new_tariff_settings(monkeypatch):
    from custom_components.solar_yield_calculator import accounting as module

    a = _accounting(10)
    a.last = QuarterTotals()
    a._unsubs = []
    a.store = SimpleNamespace(async_load=AsyncMock(return_value=None))
    a._async_save = AsyncMock()
    source_hook = Mock(return_value=Mock())
    monkeypatch.setattr(module, "async_track_state_change_event", source_hook)
    monkeypatch.setattr(module, "async_track_time_interval", Mock(return_value=Mock()))
    asyncio.run(a.async_start())
    assert source_hook.call_args.args[1] == {
        "sensor.house", "sensor.import", "sensor.export",
        "sensor.battery_energy", "sensor.market",
    }
    assert a.live.epex_eur_kwh == pytest.approx(0.09)
