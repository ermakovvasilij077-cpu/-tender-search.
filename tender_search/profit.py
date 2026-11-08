"""Расчёт рентабельности участия в закупке (поставка товара).

Учитывает снижение от НМЦ, себестоимость, логистику, НДС, налог на прибыль/УСН,
плату оператору площадки, банковскую гарантию и стоимость денег,
замороженных в обеспечении и в отсрочке оплаты.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass
class ProfitInput:
    nmc: float                         # начальная (максимальная) цена, с НДС, если vat_rate > 0
    discount_pct: float = 0.0          # снижение цены на торгах, %
    purchase_cost: float = 0.0         # закупка товара у поставщика (с входящим НДС, если vat_rate > 0)
    logistics: float = 0.0             # доставка, разгрузка, упаковка (с НДС, если vat_rate > 0)
    other_costs: float = 0.0           # прочие прямые расходы (без НДС)
    vat_rate: float = 20.0             # ставка НДС, %; 0 — продавец без НДС (УСН)
    tax_mode: str = "osno"             # "osno" (налог на прибыль), "usn6" (доходы), "usn15" (доходы − расходы)
    profit_tax_pct: float = 25.0       # налог на прибыль для ОСНО, %
    platform_fee: float = 0.0          # тариф оператора ЭТП за победу, ₽
    bid_security_pct: float = 0.0      # обеспечение заявки, % от НМЦ
    contract_security_pct: float = 0.0 # обеспечение исполнения, % от цены договора
    security_by_guarantee: bool = True # обеспечение банковской гарантией (иначе — деньгами)
    guarantee_rate_pct: float = 3.0    # стоимость БГ, % годовых от суммы гарантии
    advance_pct: float = 0.0           # аванс, % от цены договора
    contract_days: int = 60            # срок от заключения договора до оплаты, дней
    bid_days: int = 20                 # сколько дней заморожено обеспечение заявки
    cost_of_money_pct: float = 18.0    # стоимость денег (кредит/альтернатива), % годовых


@dataclass
class ProfitResult:
    contract_price: float
    revenue_net: float          # выручка без НДС
    costs_net: float            # прямые расходы без НДС
    vat_payable: float
    guarantee_cost: float
    financing_cost: float
    tax: float
    net_profit: float
    margin_pct: float           # чистая прибыль / выручка без НДС
    roi_pct: float              # чистая прибыль / вложенные собственные средства
    own_funds: float
    break_even_discount_pct: float

    def to_dict(self) -> dict:
        return asdict(self)


def _year_share(days: float) -> float:
    return max(days, 0) / 365.0


def _compute(p: ProfitInput, discount_pct: float) -> ProfitResult:
    vat = p.vat_rate / 100.0
    price = p.nmc * (1 - discount_pct / 100.0)
    revenue_net = price / (1 + vat)
    costs_net = (p.purchase_cost + p.logistics) / (1 + vat) + p.other_costs + p.platform_fee
    vat_payable = (price - revenue_net) - (p.purchase_cost + p.logistics - (p.purchase_cost + p.logistics) / (1 + vat))

    bid_sec = p.nmc * p.bid_security_pct / 100.0
    contract_sec = price * p.contract_security_pct / 100.0
    if p.security_by_guarantee:
        guarantee_cost = (bid_sec * _year_share(p.bid_days)
                          + contract_sec * _year_share(p.contract_days)) * p.guarantee_rate_pct / 100.0
        frozen_security = 0.0
    else:
        guarantee_cost = 0.0
        frozen_security = bid_sec * _year_share(p.bid_days) + contract_sec * _year_share(p.contract_days)

    advance = price * p.advance_pct / 100.0
    gross_outlay = p.purchase_cost + p.logistics + p.other_costs
    own_funds = max(gross_outlay - advance, 0.0)
    money = p.cost_of_money_pct / 100.0
    financing_cost = (own_funds * _year_share(p.contract_days) + frozen_security) * money

    pre_tax = revenue_net - costs_net - guarantee_cost - financing_cost
    if p.tax_mode == "usn6":
        tax = price * 0.06
    elif p.tax_mode == "usn15":
        tax = max(pre_tax, price * 0.01) * 0.15 if pre_tax > 0 else price * 0.01
    else:
        tax = max(pre_tax, 0.0) * p.profit_tax_pct / 100.0
    net = pre_tax - tax

    invested = own_funds + (0.0 if p.security_by_guarantee else bid_sec + contract_sec)
    return ProfitResult(
        contract_price=round(price, 2),
        revenue_net=round(revenue_net, 2),
        costs_net=round(costs_net, 2),
        vat_payable=round(vat_payable, 2),
        guarantee_cost=round(guarantee_cost, 2),
        financing_cost=round(financing_cost, 2),
        tax=round(tax, 2),
        net_profit=round(net, 2),
        margin_pct=round(net / revenue_net * 100, 2) if revenue_net else 0.0,
        roi_pct=round(net / invested * 100, 2) if invested else 0.0,
        own_funds=round(invested, 2),
        break_even_discount_pct=0.0,
    )


def break_even_discount(p: ProfitInput) -> float:
    """Максимальное снижение от НМЦ (в %), при котором чистая прибыль ещё ≥ 0."""
    lo, hi = 0.0, 100.0
    if _compute(p, lo).net_profit < 0:
        return 0.0
    for _ in range(60):
        mid = (lo + hi) / 2
        if _compute(p, mid).net_profit >= 0:
            lo = mid
        else:
            hi = mid
    return round(lo, 2)


def calculate(p: ProfitInput) -> ProfitResult:
    res = _compute(p, p.discount_pct)
    res.break_even_discount_pct = break_even_discount(p)
    return res


def format_result(r: ProfitResult) -> str:
    def rub(x: float) -> str:
        return f"{x:,.2f}".replace(",", " ").replace(".", ",") + " ₽"

    verdict = "выгодно" if r.net_profit > 0 else "убыточно"
    return "\n".join([
        f"Цена договора:              {rub(r.contract_price)}",
        f"Выручка без НДС:            {rub(r.revenue_net)}",
        f"Прямые расходы без НДС:     {rub(r.costs_net)}",
        f"НДС к уплате:               {rub(r.vat_payable)}",
        f"Банковская гарантия:        {rub(r.guarantee_cost)}",
        f"Стоимость денег:            {rub(r.financing_cost)}",
        f"Налог:                      {rub(r.tax)}",
        f"Чистая прибыль:             {rub(r.net_profit)}  ({verdict})",
        f"Рентабельность продаж:      {r.margin_pct:.2f}%",
        f"Доходность собств. средств: {r.roi_pct:.2f}%  (вложено {rub(r.own_funds)})",
        f"Снижение до нуля прибыли:   {r.break_even_discount_pct:.2f}% от НМЦ",
    ])
