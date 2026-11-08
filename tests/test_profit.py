import pytest

from tender_search.profit import ProfitInput, calculate


def test_simple_no_vat_osno():
    r = calculate(ProfitInput(nmc=1_000_000, discount_pct=10, purchase_cost=700_000,
                              vat_rate=0, cost_of_money_pct=0, profit_tax_pct=20))
    assert r.contract_price == 900_000
    assert r.net_profit == pytest.approx(200_000 * 0.8)
    assert r.break_even_discount_pct == pytest.approx(30, abs=0.01)


def test_vat_is_netted():
    r = calculate(ProfitInput(nmc=1_200_000, purchase_cost=600_000, vat_rate=20, cost_of_money_pct=0))
    assert r.revenue_net == pytest.approx(1_000_000)
    assert r.costs_net == pytest.approx(500_000)
    assert r.vat_payable == pytest.approx(100_000)


def test_guarantee_and_financing_reduce_profit():
    base = ProfitInput(nmc=1_000_000, purchase_cost=700_000, vat_rate=0, cost_of_money_pct=0)
    heavy = ProfitInput(nmc=1_000_000, purchase_cost=700_000, vat_rate=0,
                        contract_security_pct=30, guarantee_rate_pct=4, contract_days=365,
                        cost_of_money_pct=20)
    a, b = calculate(base), calculate(heavy)
    assert b.guarantee_cost == pytest.approx(300_000 * 0.04)
    assert b.financing_cost == pytest.approx(700_000 * 0.20)
    assert b.net_profit < a.net_profit
    assert b.break_even_discount_pct < a.break_even_discount_pct


def test_advance_reduces_own_funds():
    r = calculate(ProfitInput(nmc=1_000_000, purchase_cost=700_000, vat_rate=0,
                              advance_pct=30, contract_days=365, cost_of_money_pct=10))
    assert r.own_funds == pytest.approx(400_000)
    assert r.financing_cost == pytest.approx(40_000)


def test_usn6_and_loss():
    r = calculate(ProfitInput(nmc=100_000, purchase_cost=99_000, vat_rate=0,
                              tax_mode="usn6", cost_of_money_pct=0))
    assert r.tax == pytest.approx(6_000)
    assert r.net_profit < 0
    assert r.break_even_discount_pct == 0.0
