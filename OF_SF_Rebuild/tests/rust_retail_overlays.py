"""Compare new, previously unseen live Rust calendars against the original installed mirror byte for byte."""
import argparse
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import hashlib
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import secrets
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit,urlunsplit
from uuid import uuid4

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/"tests"),str(ROOT),str(ROOT/"tools")]


def run(args):
    from archive_retirement import connection
    from archive_roundtrip import test_ports,of_rebuild
    from rust_native_tls import serving
    of_rebuild.load_legacy(args.legacy)
    sys.path.insert(0,str(args.legacy/"tests"))
    from test_native_player_gateway import certificates
    from prepare_retail_overlays import build,private_backup
    from game_dispatch import Assets,PREFIX
    from realm_event_cycles import CN
    from realm_resource_versions import ReleaseView,CODE_BUNDLES,PATCH

    base=os.environ["OFSF_DATABASE_URL"]
    executable_sha256=hashlib.sha256(args.binary.read_bytes()).hexdigest()
    compared=[]
    name="native_view_"+uuid4().hex
    dsn=urlunsplit(urlsplit(base)._replace(path="/"+name))
    dpaths={release:Path(file).resolve() for release,file in (opt.split("=",1) for opt in args.delta)}
    ports=test_ports(4)
    _,http,_,manager=ports
    token=secrets.token_urlsafe(32)
    def req(port,method,route,body=None,headers=None):
        with closing(HTTPConnection("127.0.0.1",port,timeout=60)) as conn:
            conn.request(method,route,json.dumps(body).encode() if body is not None else None,headers or {})
            reply=conn.getresponse()
            return reply.status,reply.read()
    def change(op,body):
        status,b=req(manager,"POST","/admin/v1/operations/"+op,body,{"Authorization":"Bearer "+token,"Content-Type":"application/json"})
        assert status==200,(op,status,b[:700])
    with TemporaryDirectory() as folder,connection(base) as admin:
        scratch=Path(folder);certs=certificates(scratch)
        location=args.provider or scratch/"provider"
        if not args.provider:
            build(SimpleNamespace(client=args.client,legacy=args.legacy,start=None,days=1,settings=[],delta=args.delta,output=location))
        idx=json.loads((location/"index.json").read_bytes())
        stock=Assets(args.client)
        private_backup(stock,scratch)
        cache={"auto":stock}
        def compare(release,plan):
            view=cache.get(release)
            if view is None:
                view=ReleaseView(stock,release,dpaths[release].read_bytes(),dpaths[PATCH].read_bytes())
                private_backup(view,scratch);cache[release]=view
            version=view.select_plaza(plan,instant=datetime.now(CN))
            code,body=req(http,"POST","/dispatch/client_hot_update",{})
            assert code==200,body
            body=json.loads(body)
            path=urlsplit(body["hotOssUrl"]).path
            assert path=="/Resources"+("" if release=="auto" else "/pinned/"+release)
            route=f"{path}/{view.build}/"
            ptr=req(http,"GET",route+PREFIX+".version")
            assert body["currentVersion"]==view.build+"_"+version and ptr==(200,version.encode()),(release,body["currentVersion"],version,ptr)
            files=view.plaza_versions.get(version,{})
            for leaf,data in files.items():
                code,received=req(http,"GET",route+leaf)
                assert code==200 and received==data,(release,leaf,code,hashlib.sha256(received).hexdigest())
            marker=route+PREFIX+"_"+version+".bytes"
            manifest=files[PREFIX+"_"+version+".bytes"]
            assert req(http,"GET",marker,headers={"Range":"bytes=12-57"})==(206,manifest[12:58])
            assert req(http,"HEAD",marker)==(200,b"")
            code,body=req(http,"POST","/dispatch/region_info",{})
            assert code==200 and json.loads(body)["currentVersion"]==view.build+"_"+version
            if release!="auto":
                valid=CODE_BUNDLES[PATCH][0]
                with view.open(valid) as original: assert req(http,"GET",route+valid)==(200,original.read())
                if CODE_BUNDLES[release][0]!=valid:assert req(http,"GET",route+CODE_BUNDLES[release][0])[0]==404
            compared.append({"release":release,"calendar":version,"http_objects":len(files),
                             "http_bytes":sum(map(len,files.values())),"manifest_sha256":hashlib.sha256(manifest).hexdigest()})
            return marker,manifest
        admin("CREATE DATABASE "+name)
        try:
            env={"OF_CLIENT_ROOT":str(args.client),"OF_CLIENT_OVERLAYS":str(location),"OF_RETAIL_STOCK_ONLY":"0"}
            with patch.dict(os.environ,env),serving(args,dsn,certs,ports,False,token):
                first,old=compare("auto",{})
                # Both the IDs and the non-aligned seconds are legal runtime choices.
                stage=dict(theme=55,arcade=12002,activities=[260326180],opens_at="2024-08-12 01:02:13",closes_at="2089-11-18 05:24:41")
                stage2=dict(stage,theme=48,activities=[260326150],closes_at="2091-11-14 03:17:29")
                assert all(w["plan"]!=stage for w in idx["views"]["auto"]["windows"])
                change("plaza.set",stage)
                pointer=first.rsplit("/",1)[0]+"/"+PREFIX+".version"
                previous=first.rsplit(PREFIX+"_",1)[1].removesuffix(".bytes").encode()
                assert req(http,"GET",pointer)==(200,previous)
                with ThreadPoolExecutor(max_workers=6) as workers:
                    pending=[workers.submit(req,http,"POST","/dispatch/client_hot_update",{}) for _ in range(6)]
                    answers=[future.result() for future in pending]
                assert all(status==200 for status,_ in answers)
                assert len({json.loads(body)["currentVersion"] for _,body in answers})==1
                second,_=compare("auto",stage)
                assert req(http,"GET",first)==(200,old)
                tree=dict(id=101,enabled=True,opens_at="2023-01-20 04:59:13",closes_at="2080-06-18 19:23:15")
                change("blessings.set",{"trees":[tree]})
                change("plaza.set",stage2)
                plan=dict(stage2,blessings=[tree])
                compare("auto",plan)
                if not args.stock_calendar_only:
                    change("events.set",{"mode":"permanent","events":[]})
                    plan["activity_mode"]="permanent"
                    compare("auto",plan)
                for release,file in dpaths.items():change("resources.import",{"release":release,"file":str(file)})
                for release in dpaths:
                    change("resources.set",{"release":release})
                    compare(release,plan)
                mode="stock calendar" if args.stock_calendar_only else "stock and permanent calendars"
                print(f"PASS {stock.build}/{stock.patch} private_copy={stock.private_copy}: real native discovery, {mode}, old snapshot, byte-exact generated manifests and resource bundles; {len(dpaths)} pinned releases")
        finally:admin("DROP DATABASE "+name+" WITH (FORCE)")
    assert hashlib.sha256(args.binary.read_bytes()).hexdigest()==executable_sha256, "Candidate changed during test"
    if args.report:
        args.report.write_text(json.dumps({"passed":True,"executable_sha256":executable_sha256,
            "reference_build":stock.build,"reference_release":stock.patch,"mode":mode,
            "delta_sha256":{r:hashlib.sha256(p.read_bytes()).hexdigest() for r,p in dpaths.items()},
            "http_comparisons":compared},indent=2)+"\n",encoding="utf-8")


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--binary",type=Path,default=ROOT/"target/debug/of-game-server.exe")
    cli.add_argument("--legacy",type=Path,default=ROOT.parent/"OverField-Server")
    cli.add_argument("--client",type=Path,required=True)
    cli.add_argument("--delta",action="append",default=[])
    cli.add_argument("--provider",type=Path)
    cli.add_argument("--stock-calendar-only",action="store_true",help="Use a reference release predating permanent events; compare all pinned editions against its live calendar")
    cli.add_argument("--report",type=Path,help="Write candidate and delta hashes plus successful HTTP comparisons")
    cli.set_defaults(package=None,workers=2,manager=True)
    args=cli.parse_args();args.binary=args.binary.resolve();run(args)
