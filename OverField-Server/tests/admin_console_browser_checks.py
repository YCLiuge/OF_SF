"""Drive the manager workbenches in an isolated browser and realm."""
import json
import sqlite3
from contextlib import closing


def _nav(js, until, nav_id):
    js(f"document.querySelector('[data-nav={json.dumps(nav_id)}]').click()")
    until(lambda: js(f"document.querySelector('[data-nav={json.dumps(nav_id)}]')?.getAttribute('aria-current')==='true'"))


def _change(js, selector, value, event="input"):
    js(f"var f=document.querySelector({json.dumps(selector)});f.value={json.dumps(value)};f.dispatchEvent(new Event({json.dumps(event)},{{bubbles:true}}))")


def _click_btn(js, until, label, scope="#workbench"):
    expr = f"Array.from(document.querySelectorAll({json.dumps(scope + ' button')})).find(b=>b.textContent.trim()==={json.dumps(label)} && !b.hidden && !b.disabled)"
    until(lambda: js(f"!!({expr})"))
    js(f"({expr}).click()")


def verify(js, until, get, post):
    js("window.confirm=()=>true")
    verify_mail_and_codes(js, until, get)

    # Events Studio: custom stream list + staged gifts + concurrent ETag conflict
    _nav(js, until, "events")
    until(lambda: js("!!document.querySelector('.stream-row[data-entry-id=\"4008\"]')"))
    js("document.querySelector('.stream-row[data-entry-id=\"4008\"]').click()")
    js("document.querySelector('.inspector-sticky [data-mode-val=\"on\"]').click()")
    js("document.querySelector('.stream-row[data-entry-id=\"3001\"]').click()")
    js("document.querySelector('.inspector-sticky [data-mode-val=\"on\"]').click()")
    _change(js, 'select[aria-label="礼包发放方式"]', "true", "change")
    _click_btn(js, until, "保存活动排期")
    until(lambda: js("document.getElementById('dirty-banner').hidden"))
    rows = {r["id"]: r for r in get("events.get")["events"]}
    assert rows[4008]["enabled"] and rows[3001]["enabled"] and rows[3001]["staged_gifts"]

    # Concurrent edit conflict detection (412)
    js("document.querySelector('.stream-row[data-entry-id=\"4008\"]').click()")
    js("document.querySelector('.inspector-sticky [data-mode-val=\"off\"]').click()")
    post("events.set", {"events": []})
    _click_btn(js, until, "保存活动排期")
    until(lambda: js("document.getElementById('status').textContent.includes('其他操作者')"))
    _click_btn(js, until, "重新读取")
    until(lambda: js("document.getElementById('dirty-banner').hidden"))

    # World Director: Sea Plaza conflict check & save + Blessing Trees
    _nav(js, until, "world")
    _click_btn(js, until, "自定义海上舞台")
    until(lambda: js("!!document.querySelector('.entrance-matrix input[value=\"5075\"]')"))
    js("document.querySelector('.entrance-matrix input[value=\"5075\"]').click();document.querySelector('.entrance-matrix input[value=\"260815130\"]').click()")
    assert js("document.querySelector('#workbench').textContent.includes('排期冲突提示')")
    js("document.querySelector('.entrance-matrix input[value=\"5075\"]').click()")
    _click_btn(js, until, "保存舞台排期")
    until(lambda: js("document.getElementById('dirty-banner').hidden"))
    assert get("plaza.get")["activities"] == [260815130]

    _click_btn(js, until, "祈愿树排期 (63 期)")
    until(lambda: js("!!document.querySelector('.stream-row[data-entry-id]')"))
    tree_id = js("Number(document.querySelector('.stream-row[data-entry-id]').dataset.entryId)")
    js("document.querySelector('.inspector-sticky [data-mode-val=\"on\"]').click()")
    _click_btn(js, until, "即日起 30 天")
    _click_btn(js, until, "保存祈愿树排期")
    until(lambda: js("document.getElementById('dirty-banner').hidden"))
    assert get("blessings.get")["trees"][0]["id"] == tree_id

    # Gacha Studio: search, artwork load, pity edit, disable & quick enable
    _nav(js, until, "gacha")
    until(lambda: js("!!document.querySelector('.gacha-card')"))
    _change(js, 'input[aria-label="搜索卡池"]', "莫莉")
    until(lambda: js("!!document.querySelector('.gacha-card[data-pool=\"3023\"]')"))
    js("document.querySelector('.gacha-card[data-pool=\"3023\"]').click()")
    assert js("document.querySelector('.gacha-inspector').textContent.includes('雾都侦探')")
    until(lambda: js("document.querySelector('.gacha-card[data-pool=\"3023\"] img').naturalWidth>0"))

    _change(js, 'input[aria-label="搜索卡池"]', "常驻招募")
    js("document.querySelector('.gacha-card[data-pool=\"2000\"]').click()")
    _change(js, ".gacha-inspector input[type=number]", "71")
    _click_btn(js, until, "保存全部修改")
    until(lambda: js("document.getElementById('dirty-banner').hidden"))
    assert next(r for r in get("gacha.get")["pools"] if r["id"] == 2000)["pity"] == 71

    _change(js, 'input[aria-label="搜索卡池"]', "宁蒙")
    js("document.querySelector('.gacha-card[data-pool=\"3010\"]').click()")
    _change(js, '[data-control="mode"]', "off", "change")
    _click_btn(js, until, "保存全部修改")
    until(lambda: js("document.getElementById('dirty-banner').hidden"))
    assert not next(r for r in get("gacha.get")["pools"] if r["id"] == 3010)["enabled"]

    _change(js, 'input[aria-label="搜索卡池"]', "灰蓝偶像")
    until(lambda: js("!!document.querySelector('.gacha-card[data-pool=\"3010\"] button')"))
    js("document.querySelector('.gacha-card[data-pool=\"3010\"] button').click()")
    until(lambda: js("document.querySelector('.gacha-card[data-pool=\"3010\"]').textContent.includes('已开启')"))
    assert next(r for r in get("gacha.get")["pools"] if r["id"] == 3010)["enabled"]

    # Realm Settings & Overview inline capacity
    _nav(js, until, "settings")
    until(lambda: js("!!document.querySelector('input[aria-label=\"主人家园家具件数上限（0 不限）\"]')"))
    _change(js, 'input[aria-label="主人家园家具件数上限（0 不限）"]', "345")
    js("Array.from(document.querySelectorAll('#workbench button')).find(b=>b.textContent.includes('保存下次启动参数')).click()")
    until(lambda: js("document.getElementById('dirty-banner').hidden"))
    assert get("rules.get")["home_furniture_limit"] == 345

    _nav(js, until, "overview")
    # Headless software WebGL auto-detects lite mode; verify toggle to glass and back
    assert js("document.documentElement.dataset.perf==='lite'")
    js("document.getElementById('perf-toggle').click()")
    assert js("document.documentElement.dataset.perf==='glass'")
    js("document.getElementById('perf-toggle').click()")
    assert js("document.documentElement.dataset.perf==='lite'")

    # Palette switcher & Ctrl+K command palette verification
    js("document.querySelector('[data-swatch=\"azure\"]').click()")
    assert js("document.documentElement.dataset.palette==='azure'")
    js("document.querySelector('[data-swatch=\"sakura\"]').click()")
    assert js("document.documentElement.dataset.palette==='sakura'")
    js("document.getElementById('cmd-trigger').click()")
    until(lambda: js("!document.getElementById('cmd-modal').hidden"))
    _change(js, "#cmd-input", "晴海蔚蓝")
    until(lambda: js("document.querySelectorAll('#cmd-list .cmd-option').length>=1"))
    js("document.querySelector('#cmd-list .cmd-option').click()")
    assert js("document.getElementById('cmd-modal').hidden && document.documentElement.dataset.palette==='azure'")
    js("document.querySelector('[data-swatch=\"sakura\"]').click()")

    _click_btn(js, until, "调整连接上限")
    _change(js, 'input[aria-label="最大同时连接数"]', "4096")
    _click_btn(js, until, "应用上限")
    until(lambda: js("document.getElementById('live-pill-text').textContent.endsWith('/4096')"))
    assert get("capacity.get")["limit"] == 4096


def verify_mail_and_codes(js, until, get):
    _nav(js, until, "rewards")
    until(lambda: js("!!document.querySelector('[name=scope]')"))
    _change(js, "[name=scope]", "existing", "change")
    _change(js, "[name=title]", "隔离浏览器投递")
    _change(js, "[name=body]", "管理台附件测试")
    _change(js, 'input[aria-label="搜索物品名称或编号"]', "金币")
    until(lambda: js("!!document.querySelector('[data-item=\"101\"]')"))
    js("document.querySelector('[data-item=\"101\"]').click()")
    _change(js, '[data-count="101"]', "7")
    _click_btn(js, until, "立即投递邮件")
    until(lambda: js("document.querySelector('#workbench').textContent.includes('邮件已登记投递')"))
    rows = [r for r in get("mail.list")["batches"] if r["title"] == "隔离浏览器投递"]
    assert len(rows) == 1 and rows[0]["rewards"] == [{"item": 101, "quantity": 7}]

    _click_btn(js, until, "投递历史")
    until(lambda: js("document.querySelector('#workbench').textContent.includes('金币 × 7')"))

    _click_btn(js, until, "兑换码管理")
    until(lambda: js("!!document.querySelector('[name=code]')"))
    _change(js, "[name=code]", "BROWSER8")
    _click_btn(js, until, "签发兑换码")
    assert js("document.getElementById('status').textContent.includes('至少选择 1 种')")
    _change(js, 'input[aria-label="搜索物品名称或编号"]', "星石")
    until(lambda: js("!!document.querySelector('[data-item=\"102\"]')"))
    js("document.querySelector('[data-item=\"102\"]').click()")
    _change(js, '[data-count="102"]', "9")
    _click_btn(js, until, "签发兑换码")
    until(lambda: js("document.querySelector('#workbench table').textContent.includes('BROWSER8')"))
    assert next(r for r in get("codes.list")["codes"] if r["code"] == "BROWSER8")["rewards"] == {"102": 9}


def verify_password_reset(js, until, player):
    user = "console-reset"
    old = "temporary-original"
    new = "temporary-new-password"
    assert player("register", dict(username=user, password=old, nickname="口令回归"))[0] == 201
    _nav(js, until, "players")
    until(lambda: js("document.querySelector('#workbench').textContent.includes('console-reset')"))
    _click_btn(js, until, "重置密码")
    until(lambda: js("!!document.getElementById('new_password')"))
    _change(js, "#new_password", new)
    _change(js, "#confirm-password", "different-test-password")
    _click_btn(js, until, "确认重置密码")
    until(lambda: js("document.getElementById('status').textContent.includes('不一致')"))
    _change(js, "#confirm-password", new)
    _click_btn(js, until, "确认重置密码")
    until(lambda: js("document.getElementById('status').textContent.includes('已重置')"))
    assert js("!document.getElementById('new_password') && !document.querySelector('main').textContent.includes(" + json.dumps(new) + ")")
    assert player("login", dict(username=user, password=old))[0] == 401
    assert player("login", dict(username=user, password=new))[0] == 200

    # Also verify inline GM grant & audit tab
    _click_btn(js, until, "授 GM")
    until(lambda: js("document.querySelector('#workbench').textContent.includes('撤 GM')"))
    _click_btn(js, until, "游戏内 GM 授权与审计")
    until(lambda: js("document.querySelector('#workbench').textContent.includes('console-reset')"))

    # Verify Account Manager drawer: nickname update & permanent account deletion
    _click_btn(js, until, "玩家名录与账号管理")
    until(lambda: js("document.querySelector('#workbench').textContent.includes('console-reset')"))
    _click_btn(js, until, "管理账号")
    until(lambda: js("!!document.querySelector('input[aria-label=\"修改角色昵称\"]')"))
    _change(js, 'input[aria-label="修改角色昵称"]', "改名后队长")
    _click_btn(js, until, "保存角色资料")
    until(lambda: js("document.getElementById('status').textContent.includes('角色资料已保存')"))
    _click_btn(js, until, "注销与彻底删号")
    until(lambda: js("!!document.getElementById('confirm-delete-username')"))
    _change(js, "#confirm-delete-username", user)
    _click_btn(js, until, "确认永久删除该账号与角色")
    until(lambda: js("document.getElementById('status').textContent.includes('已永久删除账号')"))
    assert player("login", dict(username=user, password=new))[0] == 401
    assert player("register", dict(username=user, password=old, nickname="改名后队长"))[0] == 201


def verify_directory(js, until):
    nav_ids = js("Array.from(document.querySelectorAll('[data-nav]'), b=>b.dataset.nav)")
    assert set(nav_ids) == {"overview", "players", "moderation", "gacha", "events", "world", "rewards",
                            "notices", "operators", "settings"}
    for nav_id in nav_ids:
        _nav(js, until, nav_id)
        until(lambda: js("document.getElementById('workbench').textContent.trim().length > 20"))
        assert not js(r"/^\s*[\[{]/.test(document.getElementById('workbench').innerText)"), nav_id
    print(f"PASS {len(nav_ids)} consolidated workbenches visited; zero raw JSON rendered.")


def verify_record_workflows(js, until, get, post, state):
    js("window.confirm=()=>true")
    post("notice.publish", {"title": "公告选择验收", "body": "原始正文"})
    with closing(sqlite3.connect(state / "identity.sqlite3")) as db, db:
        db.executemany(
            "INSERT INTO realm_notices(title,content,published,active) VALUES(?,'后续公告正文',1700000000000,1)",
            ((f"后续公告{i:02}",) for i in range(35)),
        )
    _nav(js, until, "notices")
    until(lambda: js("document.querySelector('#workbench').textContent.includes('后续公告34')"))
    _click_btn(js, until, "加载更早公告")
    until(lambda: js("document.querySelector('#workbench').textContent.includes('公告选择验收')"))
    js("Array.from(document.querySelectorAll('#workbench .world-row')).find(r=>r.textContent.includes('公告选择验收')).querySelector('button').click()")
    until(lambda: js("document.getElementById('field-body')?.value==='原始正文'"))
    _change(js, "#field-body", "已编辑正文")
    _click_btn(js, until, "保存公告修改")
    until(lambda: js("!document.getElementById('field-body')"))
    js("Array.from(document.querySelectorAll('#workbench .world-row')).find(r=>r.textContent.includes('公告选择验收')).querySelectorAll('button')[1].click()")
    until(lambda: js("!document.querySelector('#workbench').textContent.includes('公告选择验收')"))

    low = 2**53 + 101
    with closing(sqlite3.connect(state / "game.sqlite", timeout=4)) as db, db:
        db.executemany(
            "INSERT INTO realm_photos(code,owner,activity,posted,name,title,tag1,tag2,tag3,snapshot,fingerprint) VALUES(?,1,1,1700000000000,'摄影者',?,'','','',x'',?)",
            ((low + i, f"照片测试{i:02}", str(i).encode()) for i in range(45)),
        )
        db.execute("INSERT INTO players(player_id,player_name) VALUES(82411,'原角色名'),(82412,'被举报名')")
        db.execute("INSERT INTO realm_public_uids(player_id,uid) VALUES(82411,600000001),(82412,600000002)")
        db.execute(
            "INSERT INTO realm_reports(reporter,target,category,channel,content,reason,photo,created) VALUES(600000001,600000002,8,0,'','图片内容',?,1700000000)",
            (low,),
        )

    _nav(js, until, "moderation")
    until(lambda: js("document.querySelector('#workbench').textContent.includes('600000001')"))
    for label in ("原角色名", "被举报名", "照片墙作品", str(low)):
        assert js(f"document.querySelector('#workbench').textContent.includes({json.dumps(label)})")
    _click_btn(js, until, "下架照片并结单")
    until(lambda: js("document.querySelector('#workbench').textContent.includes('没有待处理的玩家举报')"))
    assert get("reports.list?resolved=true")["reports"][0]["photo_text"] == str(low)
    remaining = get(f"photos.list?before={low+2}&limit=2")["photos"]
    assert [r["code"] for r in remaining] == [low + 1]

    _click_btn(js, until, "公开照片墙巡检")
    until(lambda: js("document.querySelector('#workbench').textContent.includes('照片测试44')"))
    _click_btn(js, until, "查看更早照片")
    until(lambda: js("document.querySelector('#workbench').textContent.includes('照片测试01')"))
    _click_btn(js, until, "返回最新")
    until(lambda: js("document.querySelector('#workbench').textContent.includes('照片测试44')"))
    print("PASS notice inline edit/withdraw, 64-bit photo withdrawal + one-click report resolution, and paging.")
