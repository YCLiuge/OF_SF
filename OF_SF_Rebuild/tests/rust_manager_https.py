"""Exercise both native administration transports against the synthetic realm."""
from contextlib import closing
from http.client import HTTPConnection, HTTPSConnection
import json
import ssl


def exercise(certs, local_port, https_port, password):
    context=ssl.create_default_context(cafile=str(certs/"ca.pem"))
    origin=f"https://localhost:{https_port}"
    credentials={"username":"caseworker","password":password}

    def request(path, *, secure=True, body=None, headers=None):
        client=(HTTPSConnection("localhost",https_port,timeout=8,context=context) if secure
                else HTTPConnection("127.0.0.1",local_port,timeout=8))
        with closing(client):
            client.request("POST" if body is not None else "GET",path,
                           json.dumps(body) if body is not None else None,
                           {"Content-Type":"application/json",**(headers or {})})
            response=client.getresponse()
            raw=response.read()
            data=json.loads(raw) if "application/json" in response.getheader("Content-Type","") else raw
            return response.status,data,response.getheader("Set-Cookie","")

    login="/admin/v1/auth/login"
    session="/admin/v1/auth/session"
    assert request("/admin/")[0]==200
    assert request(login,body=credentials,headers={"Origin":f"http://localhost:{https_port}"})[0]==403
    assert request("/admin/",headers={"Host":"other.invalid","X-Forwarded-Host":f"localhost:{https_port}"})[0]==400
    code,_,issued=request(login,body=credentials,headers={"Origin":origin})
    assert code==200 and "; Secure" in issued and "HttpOnly" in issued and "SameSite=Strict" in issued
    cookie=issued.split(";",1)[0]
    assert request(session,headers={"Cookie":cookie})[1]["result"]["role"]=="operator"
    assert request("/admin/v1/operators",headers={"Cookie":cookie})[0]==403
    assert request("/admin/v1/openapi.json",headers={"Cookie":cookie})[1]["components"]["securitySchemes"]["cookieAuth"]["name"]==cookie.split("=")[0]
    assert request("/admin/v1/auth/logout",body={},headers={"Cookie":cookie,"Origin":origin})[0]==200
    assert request(session,headers={"Cookie":cookie})[0]==401

    # A TCP SSH forward preserves the browser Host and Origin, including the local port.
    forwarded=f"localhost:{https_port}"
    local_headers={"Host":forwarded,"Origin":"http://"+forwarded}
    code,_,issued=request(login,secure=False,body=credentials,headers=local_headers)
    assert code==200 and "; Secure" not in issued and issued.split("=")[0]!=cookie.split("=")[0]
    local_cookie=issued.split(";",1)[0]
    assert request(session,secure=False,headers={**local_headers,"Cookie":local_cookie})[0]==200
    assert request("/admin/v1/auth/logout",secure=False,body={},headers={**local_headers,"Cookie":local_cookie})[0]==200
    assert request(login,secure=False,body=credentials,headers={**local_headers,"Origin":f"http://localhost:{local_port}"})[0]==403
    assert request("/admin/",secure=False,headers={"Host":"other.invalid","X-Forwarded-Host":forwarded})[0]==400
