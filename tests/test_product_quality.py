import hashlib
import json

import pytest
from PIL import Image, ImageDraw

from meta_ai_center.engine import Engine
from meta_ai_center.product_quality import compare_product
from test_background_edit_engine import advance_to_send, pilot, submitted_item


def photo(path, bg, *, defect=None, offset=0, transparent=False):
    image = Image.new("RGBA", (360, 400), (0, 0, 0, 0) if transparent else bg)
    draw = ImageDraw.Draw(image)
    x = 65 + offset
    if defect != "absent":
        draw.rounded_rectangle((x, 90, x + (125 if defect == "shape" else 202), 280),
                               radius=16, fill="purple" if defect == "colour" else "#22669a")
        draw.rectangle((x + 12, 109, x + 100, 174), fill="#d96918")
        if defect != "print":
            for i in range(5):
                draw.rectangle((x+20+i*14, 117+i*2, x+25+i*14, 162-i*3), fill="white")
        if defect != "part":
            draw.ellipse((x+72, 282, x+125, 333), fill="#554d49")
    image.save(path)
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize("defect", [None, "colour", "shape", "part", "print", "absent"])
def test_product_compare_distinguishes_background_from_product(tmp_path, defect):
    src, out = tmp_path/"source.png", tmp_path/"result.png"
    photo(src, "white", transparent=True)
    photo(out, "wheat", defect=defect, offset=17)
    verdict = compare_product(src, out)
    assert verdict["verdict"] == ("pass" if defect is None else "reject"), verdict


def prepare_catalog_reference(store, account, run, tmp_path):
    path = tmp_path/"product.png"
    ref = photo(path,"white")
    store.set_setting("reference_"+ref, {"path":str(path)})
    with store.transaction() as db:
        db.execute("UPDATE runs SET recipe=json_set(recipe,'$.reference_id',?) WHERE id=?", (ref,run))
        db.execute("UPDATE pilot_items SET reference_id=? WHERE id='A1'",(ref,))
    return ref


def saved_turn(engine, account, ref, tmp_path, turn, defect, bg="wheat", *, output_key=None, queue_quality=False):
    send = advance_to_send(engine, account, ref)
    run = send["payload"]["run_id"]
    assert send["payload"]["text"] == "Fon değiştir"
    room = "https://www.meta.ai/prompt/room" + str(turn)
    output_key = output_key or "output" + str(turn)
    engine.acknowledge(account,send["id"],{"outcome":"ok","chat_url":room, "message_confirmed":True,
        "response_complete":True,"target_message_id":"turn"+str(turn),"output_key":output_key})
    cmd = engine.poll(account)
    assert cmd["kind"] == "save_edit" and cmd["payload"]["chat_url"] == room
    dest = tmp_path / f"out{turn}.png"
    sha = photo(dest, bg, defect=defect)
    engine.archive.commit(account,"edit:"+run,dest,sha,run,edit_command_id=cmd["id"])
    result = {"outcome":"ok", "output_key":output_key, "sha256":sha}
    options = {"queue_cell_quality":True} if queue_quality else {}
    engine.acknowledge(account,cmd["id"],result,**options)
    assert engine.acknowledge(account,cmd["id"],result,**options)["replayed"]
    return run, sha


@pytest.mark.parametrize("recovers", [False, True])
def test_rejection_retries_same_original_in_new_chat_across_restart(submitted_item, tmp_path, recovers):
    store,engine,account,first,_ = submitted_item
    ref = prepare_catalog_reference(store,account,first,tmp_path)
    for pos in range(1,4):
        archive = engine.archive
        engine = Engine(store)
        engine.archive = archive
        accepted = recovers and pos == 2
        run,sha = saved_turn(engine, account, ref, tmp_path, pos, None if accepted else "colour")
        row = store.one("SELECT state,generated,recipe FROM runs WHERE id=?",(run,))
        recipe = json.loads(row["recipe"])
        assert recipe.get("quality_attempt",1) == pos
        assert recipe["reference_id"] == ref
        if accepted:
            assert row["state"] == "completed" and row["generated"] == 1
            assert recipe["result_sha256"] == sha and recipe["product_check"]["verdict"] == "pass"
            break
        assert row["state"] == "review" and row["generated"] == 0
        assert recipe["rejected_sha256"] == sha and "result_sha256" not in recipe
    assert engine.poll(account) is None
    assert len(store.all("SELECT id FROM commands WHERE kind='send_edit'")) == pos
    assert len(store.all("SELECT DISTINCT chat_id FROM image_chats")) == pos
    item = store.one("SELECT run_id,status FROM pilot_items WHERE id='A1'")
    assert item == {"run_id":run, "status":"submitted" if recovers else "rejected"}


def test_review_rejection_and_stale_approval(submitted_item, tmp_path):
    from types import SimpleNamespace
    from meta_ai_center.product_pilot import ProductPilot
    store, engine, account, first, _ = submitted_item
    ref = prepare_catalog_reference(store,account,first,tmp_path)
    mode = ProductPilot(SimpleNamespace(store=store, data=tmp_path, engine=engine))
    saved_turn(engine, account, ref, tmp_path, 1, None)
    result = mode.review({"item_id":"A1","run_id":first,"decision":"reject","reason":"Baskı değişti"})
    assert result["status"] == "queued" and "2. deneme" in result["detail"]
    with pytest.raises(ValueError):
        mode.queue_link("A1")
    second,_ = saved_turn(engine, account, ref, tmp_path, 2, None, bg="tan")
    for stale in ({"run_id":first}, {}):
        with pytest.raises(ValueError):
            mode.review(dict(stale, item_id="A1",decision="approve",send_link=False))
    assert mode.review(dict(item_id="A1",run_id=second,decision="approve",send_link=False))["status"]=="approved"



def test_studio_background_unchanged_after_product_move(tmp_path):
    a,b = tmp_path/"a.png",tmp_path/"b.png"
    photo(a,"white")
    photo(b,"white",offset=18)
    assert compare_product(a,b)["verdict"] == "reject"


def test_manual_rejection_of_repeated_file_persists(submitted_item, tmp_path):
    from types import SimpleNamespace
    from meta_ai_center.product_pilot import ProductPilot
    store,engine,account,first,_ = submitted_item
    ref = prepare_catalog_reference(store,account,first,tmp_path)
    mode = ProductPilot(SimpleNamespace(store=store,data=tmp_path,engine=engine))
    saved_turn(engine,account,ref,tmp_path,1,None)
    mode.review(dict(item_id="A1",run_id=first,decision="reject",reason="Ambalaj hatalı"))
    saved_turn(engine,account,ref,tmp_path,2,None)
    saved_turn(engine,account,ref,tmp_path,3,None)
    row = mode.item("A1")
    assert row["status"] == "rejected" and mode.view(row)["has_result"]
    assert "daha önce reddedilen" in row["detail"]
    assert mode.preview("A1","result")["data"].startswith("data:image/")
    with pytest.raises(ValueError):
        mode.queue_link("A1")


def test_default_brand_instruction_keeps_ambiguous_small_print_for_review(tmp_path):
    from meta_ai_center.product_pilot import DEFAULT_PROMPT
    a,b = tmp_path/"a.png",tmp_path/"b.png"
    photo(a,"white")
    photo(b,"wheat",defect="print")
    assert compare_product(a,b,prompt=DEFAULT_PROMPT)["verdict"] == "uncertain"
