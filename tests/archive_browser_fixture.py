"""Isolated center for the real-extension archive acceptance test; no live data."""
from pathlib import Path
import sys
import os

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from meta_ai_center.server import make_server

root = Path(__file__).resolve().parents[1]
data = Path(os.environ.get('META_CENTER_TEST_OUT', str(root / 'Merkez_test_kanitlari/akis_eski_gorsel_20261124'))) / 'state'
app, server = make_server(root, data, 18766)
print('Isolated archive fixture: ' + app.url, flush=True)
try:
    server.serve_forever(poll_interval=0.3)
finally:
    server.server_close()
    app.store.close()
