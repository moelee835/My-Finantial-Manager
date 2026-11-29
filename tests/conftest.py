import textwrap

import pytest

from fin_agent.config import load_config
from fin_agent.service import PortfolioService

CONFIG = """
accounts:
  - id: samsung
    name: 삼성증권
    broker: manual
    cash: 1000000
    holdings:
      - {symbol: "005930", name: 삼성전자, quantity: 100, avg_price: 60000}
  - id: auto
    name: 모의자동
    broker: paper
    cash: 5000000
    holdings:
      - {symbol: "005930", name: 삼성전자, quantity: 20, avg_price: 65000}
manual_assets:
  - {name: 정기예금, asset_class: 현금, value: 10000000}
targets:
  - {symbol: "005930", name: 삼성전자, asset_class: 주식, weight: 0.30}
  - {symbol: "069500", name: KODEX 200, asset_class: 주식, weight: 0.20}
rebalance: {band: 0.02, min_trade_amount: 100000, cash_buffer: 0, preferred_account: auto}
risk:
  max_order_amount: 1000000
  max_daily_amount: 2000000
  max_orders_per_day: 5
  max_position_weight: 0.40
  market_hours_only: false
prices: {"005930": 70000, "069500": 35000, "000660": 180000}
data_dir: DATA_DIR
"""


@pytest.fixture
def cfg_path(tmp_path):
    p = tmp_path / "portfolio.yaml"
    p.write_text(CONFIG.replace("DATA_DIR", str(tmp_path / "data")), encoding="utf-8")
    return p


@pytest.fixture
def svc(cfg_path):
    return PortfolioService(load_config(cfg_path))
