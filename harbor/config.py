"""パス設定。

読み取り専用の同梱データ（基準表・岸壁対応表）はリポジトリ内の data/ にある。
実行中に書き込むもの（信号スナップショット、学習した所要時間）は STATE_DIR に置き、
Docker ではボリュームを当ててコンテナを作り直しても蓄積が消えないようにする。
"""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# 同梱データ（イメージに含まれる。書き換えない）
DATA_DIR = ROOT / "data"
INTERVAL_TABLE = DATA_DIR / "interval_table.csv"
BERTHS_FILE = DATA_DIR / "berths.yaml"

# 実行中に書き込むもの
STATE_DIR = Path(os.environ.get("HARBOR_STATE_DIR", DATA_DIR))
SNAPSHOT_DIR = STATE_DIR / "snapshots"
OFFSETS_FILE = STATE_DIR / "transit_offsets.json"
