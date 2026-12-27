"""Test both servers, with parameter files listed in the worst order.

Before policyengine-core 3.26.3, parameters are uprated in the order their
files are listed, so the calculator must put that list in name order itself.
"""

import os
import sys
from pathlib import Path

import pytest
from policyengine_core.parameters import parameter_node
from starlette.testclient import TestClient

SOURCE = Path(__file__).parents[1] / "src"

COUPLE = {
    "num_children": 2,
    "is_couple": True,
    "partner_income": 6000,
    "monthly_rent": 800,
    "income_max": 80000,
}


@pytest.fixture(scope="module", params=["deployed", "local"])
def client(request):
    listdir = os.listdir

    def in_reverse_order(path="."):
        return sorted(listdir(path), reverse=True)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(os, "listdir", in_reverse_order)
        # Undo the ordering that the other server put in place.
        patch.setattr(parameter_node, "os", os)
        if request.param == "deployed":
            patch.syspath_prepend(str(SOURCE / "uk_budget_data"))
            import modal_app

            yield TestClient(modal_app.fastapi_app.local())
        else:
            patch.syspath_prepend(str(SOURCE))
            from uk_budget_data import api

            yield TestClient(api.app)


def by_income(client, **inputs):
    response = client.post("/complete-mtr", json={**COUPLE, **inputs})
    assert response.status_code == 200, response.text
    return {round(row["employment_income"]): row for row in response.json()["mtr_data"]}


@pytest.mark.parametrize("year, expected", [(2026, 2329.27), (2029, 2484.94)])
def test_child_benefit_is_uprated(client, year, expected):
    # Forecasts by the pinned model, so near but not equal to later actual rates.
    rows = by_income(client, year=year)
    assert rows[0]["child_benefit"] == pytest.approx(expected, abs=0.01)


@pytest.mark.parametrize(
    "income, universal_credit, net_income",
    [
        (15000, 16072.22, 38814.05),
        # Universal Credit ends just above the first of these.
        (57000, 97.03, 51884.66),
        (58000, 0, 52367.62),
    ],
)
def test_universal_credit_is_uprated(client, income, universal_credit, net_income):
    row = by_income(client, year=2026)[income]
    assert row["universal_credit"] == pytest.approx(universal_credit, abs=0.01)
    assert row["household_net_income"] == pytest.approx(net_income, abs=0.01)


def test_number_text_gives_the_same_answer(client):
    text = {"partner_income": "6000", "monthly_rent": "800", "num_children": "2"}
    assert by_income(client, year=2026, **text) == by_income(client, year=2026)


def test_loan_number_text_gives_the_same_answer(client):
    numbers = {"starting_salary": 33300, "loan_amount": 22000, "year": 2027}
    text = {name: str(number) for name, number in numbers.items()}
    answers = [client.post("/calculate", json=given) for given in (numbers, text)]
    assert [answer.status_code for answer in answers] == [200, 200]
    assert answers[0].json() == answers[1].json()


NOT_NUMBERS = [
    '"abc"',
    '"12 apples"',
    '"1,200"',
    '""',
    '"nan"',
    '"inf"',
    "NaN",
    "Infinity",
    '"\\ud83d"',
]
FIELDS = [
    ("/complete-mtr", "year"),
    ("/complete-mtr", "num_children"),
    ("/complete-mtr", "monthly_rent"),
    ("/complete-mtr", "partner_income"),
    ("/complete-mtr", "income_max"),
    ("/complete-mtr", "exact_income"),
    ("/calculate", "starting_salary"),
    ("/calculate", "loan_amount"),
    ("/calculate", "salary_growth_rate"),
    ("/calculate", "year"),
    ("/calculate", "postgrad_balance"),
    ("/calculate", "interest_rate"),
]


@pytest.mark.parametrize("value", NOT_NUMBERS)
@pytest.mark.parametrize("route, field", FIELDS)
def test_other_text_gets_a_clear_error(client, monkeypatch, route, field, value):
    def stand_in(*args, **kwargs):
        raise AssertionError("the model was given this request")

    for module in (
        "student_loan_effective_ni",
        "uk_budget_data.student_loan_effective_ni",
    ):
        if module in sys.modules:
            monkeypatch.setattr(sys.modules[module], "Simulation", stand_in)
    response = client.post(
        route,
        content=f'{{"{field}": {value}}}',
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", field]
