"""Isolated UI acceptance server: no Meta, mail, profiles or production worker."""
from __future__ import annotations

import argparse
import base64
import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PIL import Image
from meta_ai_center.server import make_server


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--data', type=Path, required=True)
    args = parser.parse_args()
    args.data.mkdir(parents=True, exist_ok=True)
    (args.data / 'panel.key').write_text('local-flows-fixture', encoding='utf8')
    app, server = make_server(Path(__file__).resolve().parents[1], args.data, 0)
    account = app.store.add_account('TEST · Üretim yapılmaz')
    app.store.pair(app.store.pairing(account))
    with app.store.transaction() as db:
        db.execute("UPDATE accounts SET state='ready' WHERE id=?", (account,))
    buf = io.BytesIO()
    Image.new('RGB', (240, 160), '#62957a').save(buf, format='PNG')
    reference = app.reference('data:image/png;base64,' + base64.b64encode(buf.getvalue()).decode())
    value = {'reference_id': reference['reference_id'], 'prompts': ['Hazırlık bir', 'Hazırlık iki', '20 görsel üret', '20 adet daha'], 'batch_size': 20, 'max_cycles': 1}
    app.store.save_flow('TEST · Hazır botanik akışı', value)
    print(app.url + '/#local-flows-fixture', flush=True)
    # serve_forever only: the workers which open accounts or call Meta never start.
    try:
        server.serve_forever(poll_interval=0.3)
    finally:
        server.server_close()
        app.store.close()


if __name__ == '__main__':
    main()
