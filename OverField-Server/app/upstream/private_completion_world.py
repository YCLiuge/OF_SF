"""Opt-in completion of personal, permanent world and achievement records."""
from network.msg_id import MsgId
from proto import net_pb2 as pb
from utils import db
from utils.achievement_dates import definitions, group_dates, remember_observed
from utils.res_loader import res


def _receipts(player, system, keys):
    db.conn.executemany("INSERT OR IGNORE INTO claimed_rewards(player_id,system,key) VALUES(?,?,?)",
                        ((player, system, str(key)) for key in keys))


def _map_records(player):
    from private_collection_queries import moon_scene
    from private_map_progress import AREA, catalog
    from private_region_devices import catalog as devices
    from private_story_entry import SMALL_PLAZA_DEVICE
    caps, markers, area_points = catalog()
    point_keys = [(player, f"map_points:{scene}", f"{kind}:{item}", 1)
                  for item, locations in markers.items() for scene, kind in locations.items()]
    point_keys.extend((player, f"map_points:{scene}", f"{AREA}:{item}", 1) for scene, item in area_points)
    db.conn.executemany("INSERT OR IGNORE INTO player_kv VALUES(?,?,?,?)", point_keys)
    db.conn.executemany("INSERT INTO player_kv VALUES(?,'ach',?,?) ON CONFLICT(player_id,ns,k) "
                        "DO UPDATE SET v=excluded.v WHERE CAST(v AS INTEGER)<excluded.v",
                        ((player, f"exp:{scene}", sum(groups.values())) for scene, groups in caps.items()))
    db.conn.execute("INSERT OR IGNORE INTO player_kv VALUES(?,'map_points','indexed_v1',1)", (player,))

    existing = {item:(kind, raw) for item, kind, raw in db.conn.execute(
        "SELECT item_id,collection_type,item_blob FROM collections WHERE player_id=?", (player,))}
    collects, claimed = [], []
    moons = {10: [], 11: []}
    for item, config in res.index("CollectionItem", "collection_item").items():
        kind = config["new_collection_type"]
        if kind in moons:
            if moon_scene(item, kind) is not None:
                moons[kind].append(item)
        elif 1 <= kind <= 9:
            saved_kind, raw = existing.get(item, (None, None))
            row = pb.PBCollectionRewardData.FromString(raw) if raw else pb.PBCollectionRewardData()
            row.item_id, row.status = item, pb.Reward
            data = row.SerializeToString()
            if data != raw or saved_kind != kind:
                collects.append((player, item, kind, data))
            if kind < 8:
                claimed.append(item)
    db.conn.executemany("INSERT OR REPLACE INTO collections(player_id,item_id,collection_type,item_blob) "
                        "VALUES(?,?,?,?)", collects)
    _receipts(player, "collection", claimed)
    _receipts(player, "collected_moons", moons[10])
    _receipts(player, "emotion_moons", moons[11])

    for (scene, device), (_, levels) in devices()[0].items():
        raw = db.get_area(player, scene, device)
        area = pb.AreaData.FromString(raw) if raw else pb.AreaData(area_id=device)
        area.area_state = pb.AreaData.Unlock
        area.level = max(area.level, max(levels))
        area.ClearField("items")  # Transient preview of the next upgrade's reward.
        updated = area.SerializeToString()
        if raw != updated:
            db.set_area(player, scene, device, updated)
    _receipts(player, "area_first_unlock", (SMALL_PLAZA_DEVICE,))


def _complete_boxes(player, zone, scene):
    from private_boxes import refresh_seconds
    boxes = res.index("TreasureBox", "treasure_box")
    completed = []
    for index, point in enumerate(scene.get("CollectionTreasureInfos", ())):
        template, key = point["ID"], point.get("Index", index if zone > 0 else 0)
        if template not in boxes or refresh_seconds(template):
            continue
        config = boxes[template]
        data = pb.TreasureBoxData(index=key, box_id=template, state=pb.TreasureBoxState_Open,
                                  type=config.get("new_treasure_box_type", 0))
        # Keep previously rolled contents available for pickup.
        db.conn.execute("INSERT INTO private_boxes(player_id,zone,dynamic,idx,template,data,claimed) "
                        "VALUES(?,?,0,?,?,?,1) ON CONFLICT(player_id,zone,dynamic,idx) DO UPDATE SET "
                        "template=excluded.template,data=excluded.data,claimed=1,refresh=0 WHERE private_boxes.data IS NULL",
                        (player, zone, key, template, data.SerializeToString()))
        completed.append((key, config))
    return completed


def _field_records(player):
    from private_field_activities import RIDDLE, map_of_riddle
    from private_flag_battle import public_battles, scenic_spots
    for scene, config in res.index("ScenesConfigAsset", "Scenes", "ID").items():
        for ns, keys in (("scenic_spots", scenic_spots(scene)), ("flag_wins", public_battles(scene))):
            db.conn.executemany("INSERT INTO player_kv VALUES(?,?,?,1) ON CONFLICT(player_id,ns,k) "
                                "DO UPDATE SET v=1 WHERE CAST(v AS INTEGER)<1",
                                ((player, f"{ns}:{scene}", str(key)) for key in keys))
        _complete_boxes(player, scene, config)
    db.conn.executemany("INSERT INTO realm_field_activities(player,scene,kind,id,state,wins) VALUES(?,?,?,?,?,1) "
                        "ON CONFLICT(player,scene,kind,id) DO UPDATE SET wins=MAX(wins,1),"
                        "state=CASE WHEN started=0 THEN excluded.state ELSE state END "
                        "WHERE wins<1 OR (started=0 AND state!=excluded.state)",
                        ((player, map_of_riddle(row), RIDDLE, key, pb.Finish)
                         for key, row in res.index("Riddle","riddle").items()))
    for key, row in res.index("Challenge", "challenge").items():
        scene = row.get("scene_i_d")
        if scene:
            # An unlock has no measured time; only real scores qualify for the friend leaderboard.
            data = pb.ChallengeData(challenge_id=key, state=pb.Finish)
            db.conn.execute("INSERT OR IGNORE INTO challenges(player_id,scene_id,challenge_id,challenge_blob) "
                            "VALUES(?,?,?,?)", (player, scene, key, data.SerializeToString()))


def _exploration_dungeons(player):
    from private_dungeons import ensure_facts_table
    ensure_facts_table()
    stages = res.index("ScenesConfigAsset", "Dungeons", "ID")
    quests = res.index("Dungeon", "dungeon_quest")
    monsters = res.index("DungeonMonsterTags", "monster_character_data")
    goals = set()
    for key, row in res.index("Dungeon", "dungeon").items():
        if row.get("new_mission_type") != pb.EMissionType_Dungeon or key not in stages:
            continue
        raw = db.get_dungeon(player, key)
        data = pb.DungeonData.FromString(raw) if raw else pb.DungeonData(dungeon_id=key)
        data.enter_times = max(data.enter_times, 1)
        data.finish_times = max(data.finish_times, 1)
        objectives = quests.get(row.get("dengeon_quest_i_d"), {}).get("dungeon_quest_group_info", ())
        if objectives:
            goals.update(r["achieve_condition_i_d"] for r in objectives if r.get("achieve_condition_i_d"))
            data.all_task_finished = True
            if row.get("reward_i_d"):
                data.task_finish_reward = pb.Reward
        stage = stages[key]
        coins = {r.get("Index",0) for r in stage.get("CoinInfos", ())}
        data.coins.extend(sorted(coins.difference(data.coins)))
        units = {(r.get("Index",0), r["UnitID"]) for r in stage.get("MonsterInfos", ()) if r.get("UnitID")}
        data.monsters.extend(sorted({idx for idx, _ in units}.difference(data.monsters)))
        facts = [(player,key,"monster",idx,unit) for idx,unit in units]
        facts.extend((player,key,"boss",idx,unit) for idx,unit in units if monsters.get(unit,{}).get("new_tag")==3)
        for idx, box in _complete_boxes(player, -key, stage):
            facts.append((player,key,"box",idx,0))
            if box.get("new_treasure_box_reward_type") == 4:
                data.is_open_secret_box = True
        db.conn.executemany("INSERT OR IGNORE INTO private_dungeon_facts VALUES(?,?,?,?,?)", facts)
        updated = data.SerializeToString()
        if updated != raw:
            db.set_dungeon(player, key, updated)
    return goals


def _character_milestones(player, goals):
    actors = res.index("Character", "character")
    tracks = res.index("Character", "character_achieve")
    rewards = res.index("Character", "character_achieve_reward")
    for raw in db.get_characters(player):
        char = pb.Character.FromString(raw)
        actor = char.character_id
        cfg = actors.get(actor, {})
        badges = {r["achieve_i_d"] for r in tracks.get(cfg.get("character_achieve_i_d"), {}).get("achieve_info", ())}
        tiers = {r["num"] for r in rewards.get(cfg.get("achieve_reward_i_d"), {}).get("achieve_reward_info", ())
                 if r.get("reward_item_i_d") and not r.get("new_reward_price_type")}
        goals.update(badges)
        _receipts(player, "chr_badge", (f"{actor}:{badge}" for badge in badges))
        _receipts(player, "chr_achieve", (f"{actor}:{tier}" for tier in tiers))
        char.rewarded_achievement_id_lst.extend(sorted(badges.difference(char.rewarded_achievement_id_lst)))
        char.reward_index_lst.extend(sorted(tiers.difference(char.reward_index_lst)))
        updated = char.SerializeToString()
        if updated != raw:
            db.set_character(player, actor, updated)


def _achievement_books(player, pending, goals):
    from private_archaeology import CATALOG, conditions, entries
    from private_crafts import GROUP, rewards
    from private_initial_queries import badge_catalog
    book, _ = definitions()
    goals.update(book)
    _receipts(player, "achieve_one", book)
    _receipts(player, "achieve_group", (r["achieve_group_i_d"] for r in res.index("AchieveQuest","achieve_quest").values()
                                       if r.get("reward_i_d")))
    _character_milestones(player, goals)
    for kind in (*GROUP, pb.LIFE_TYPE_Gathering):
        milestones = rewards(kind)
        goals.update(milestones)
        _receipts(player, "life_achieve", milestones)
    for kind in CATALOG:
        exhibits = [r for r in entries(kind).values() if r.get("collection_i_d")]
        _receipts(player, "got_ids", (r.get("item_i_d",r["i_d"]) for r in exhibits))
        _receipts(player, "treasure_illustration", (f"{kind}:{r['i_d']}" for r in exhibits))
        milestones = [r["achieve_i_d"] for r in conditions(kind)]
        goals.update(milestones)
        _receipts(player, "treasure_achieve", milestones)
    goals.update(badge_catalog().achievement_ids)
    _receipts(player, "badge_achieve", (r["achieve_condition_i_d"]
              for group in res.index("MoonStone","stone_reward_quest_data").values()
              for r in group.get("stone_reward_quest_data_group_info", ()) if r.get("achieve_condition_i_d")))
    _receipts(player, "badge_page", (r["scene_i_d"] for r in res.index("MoonStone","stone_area_data").values()
                                     if r.get("reward_text_i_d") in {1001,1002,1003,1004,1005,1051,1052,1053}))

    rules = res.index("Achieve", "achieve")
    existing = dict(db.conn.execute("SELECT achieve_id,achieve_blob FROM achieve WHERE player_id=?", (player,)))
    notice = pb.AchieveNotice(status=pb.StatusCode_OK)
    for key in sorted(goals):
        target = rules.get(key, {}).get("count_param", 0)
        raw = existing.get(key)
        record = pb.Achieve.FromString(raw) if raw else pb.Achieve(achieve_id=key)
        if record.count < target:
            record.count = target
            db.set_achieve(player, key, record.SerializeToString(), record_finish=False)
            notice.achieves.add().CopyFrom(record)
    # A recorded or first-observed original completion date takes precedence over redemption.
    missing = book.keys() - group_dates(db.conn, player, book).keys()
    if missing:
        remember_observed(db.conn, player, missing)
    if notice.achieves:
        pending.notices.append((MsgId.AchieveNotice, notice))


def complete_world(session, pending):
    """Write into the caller's redemption transaction; publish updated counts only on success."""
    player = session.player_id
    _map_records(player)
    _field_records(player)
    _achievement_books(player, pending, _exploration_dungeons(player))
