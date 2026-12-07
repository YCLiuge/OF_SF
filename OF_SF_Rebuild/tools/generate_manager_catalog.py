"""Regenerate built-in operator labels, immutable catalogues and original JSON schemas."""
from argparse import ArgumentParser
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from of_rebuild import load_legacy


def generate(legacy):
    load_legacy(legacy)
    from realm_admin import OPERATIONS,execute
    from realm_reward_catalog import catalog
    import realm_plaza as plaza
    import realm_blessings as blessing
    import realm_permanent_events as permanent
    import realm_resource_versions as resources
    from realm_event_cycles import stock_activities,stock_arcades,stock_themes
    from realm_events import SAKURA
    target=ROOT/"crates/game-server/content"
    def save(filename,data):
        (target/filename).write_bytes(json.dumps(data,ensure_ascii=False,separators=(",",":"),sort_keys=True).encode())
    save("manager-rewards.json",catalog())
    with TemporaryDirectory() as scratch:
        state=Path(scratch)
        static={}
        for name in ["gacha.catalog","gacha.get","events.catalog","rules.catalog","blessings.catalog","plaza.catalog"]:
            static[name]=execute(state,name,{},lambda *a,**kwargs:None)
    save("manager-catalog.json",static)
    save("manager-schemas.json",OPERATIONS)
    def calendar(c):
        return [[i,r["opening_time"],r["closing_time"]] for i,r in c.rows.items()]
    roots=legacy/"resources/data"
    from utils.res_loader import res
    from private_entitlements import catalog as entitlements
    from private_all_items import _templates
    res.load(roots.parent)
    stacks,collected,instances,inscriptions,roster=_templates(entitlements())
    save("all-items.json",{"ids":sorted(stacks|collected|set(instances)|inscriptions),"collection":sorted(collected),
                           "characters":sorted(roster),"pets":sorted(k for k,kind in instances.items() if kind=="pet")})
    cfg={r["key"]:r.get("values",[]) for r in json.loads((roots/"GlobalConfig.json").read_bytes())["config"]["datas"] if r.get("key")}
    save("manager-calendar.json",{
        "photo":sorted(plaza.photo_editions()),"passes":sorted(plaza.dated_passes()),"sakura":list(SAKURA),
        "themes":calendar(stock_themes()),"arcades":calendar(stock_arcades()),
        "sakura_themes":[k for k,r in plaza.themes().items() if "/樱花季/" in r["asset_path"]],
        "activity_series":{str(k):calendar(v) for k,v in stock_activities().items()},
        "activities":[[i,r.get("new_activity_type",0),r.get("opening_time","")] for i,r in permanent.activities().items()],
        "fireworks_hours":[int(cfg[k][0]) for k in ("Fireworks_Party_StartRealTime","Fireworks_Party_StartGameTime")],
        "patch":resources.PATCH,"deltas":{i:resources.catalog_files(i) for i in resources.CODE_BUNDLES},
    })

if __name__=="__main__":
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("--legacy",type=Path,default=ROOT.parent/"OverField-Server")
    generate(parser.parse_args().legacy)
