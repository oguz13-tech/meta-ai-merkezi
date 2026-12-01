"""Real local panel shutdown acceptance, with no Meta/profile/mail actions."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from meta_ai_center.server import make_server


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--data', type=Path, required=True)
    args = parser.parse_args()
    args.data.mkdir(parents=True, exist_ok=True)
    (args.data/'panel.key').write_text('local-shutdown-fixture',encoding='utf-8')
    center, server = make_server(Path(__file__).resolve().parents[1],args.data,0)
    account = center.store.add_account('TEST · Dış bağlantı kurulmaz')
    center.store.pair(center.store.pairing(account))
    with center.store.transaction() as db:
        db.execute("UPDATE accounts SET state='ready' WHERE id=?",(account,))
    center.engine.start({'reference_id':'fixture','prompts':['bir','iki','üç','devam'],'batch_size':20,'max_cycles':0},[account])
    center.lifecycle.profile_closer = lambda: []
    center.lifecycle.arm(server)
    print(center.url+'/#local-shutdown-fixture',flush=True)
    try:
        server.serve_forever(poll_interval=0.1)
    finally:
        center.stop.set()
        server.server_close()
        center.store.close()
        print('FIXTURE_EXITED',flush=True)


if __name__ == '__main__':
    main()
