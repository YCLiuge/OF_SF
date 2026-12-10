# of-mod-service

Run the same executable in two independent processes for each realm. The realtime process owns the legacy Mod rooms and can bridge opted-in players to a local game server. The content process serves a read-only release directory. Neither process is needed for native game admission.

## Windows Service Control Manager

Register each role as a Windows own-process service with a distinct identity. Put the service name in the role's command line using `--service-name`; it must match the name registered with SCM. For example, configure `OFModRealtime` with ImagePath `"D:\OF-SF\mod\v1\of-mod-service.exe" realtime --service-name OFModRealtime --listen 127.0.0.1:9000 --drain-seconds 5`. Configure the content role with a separately named service and its own release directory. The service reports running after its listeners have bound and the configured content indexes have passed validation. SCM stop and shutdown close admission and wait at most `--drain-seconds` (default 2) for the remaining work. Allow active downloads enough time to finish before changing the fixed legacy ingress.

## Realtime process

```text
of-mod-service realtime --listen 127.0.0.1:9000 --workers 4 --max-connections 12000
```

Choose the legacy endpoint the clients can already reach. Each realtime process has its own nickname index and rooms. A legacy nickname is an online Mod connection name. A legacy room or nickname has no native game authority. Game rooms relay actions between their host and members. Their game rules and secrets execute in the client module. The service keeps screen controls and play position in memory. It carries picture digests over the realtime connection.

The optional managed listener uses `--ws-listen 127.0.0.1:9001`. Terminate TLS at a trusted reverse proxy and forward the upgrade for `/mod/v1/session`, with the `ofsf.mod.player.v1` subprotocol. Restrict the plaintext origin to local connections. Set `OFSF_MOD_PIPE` to the same local named pipe as the game server and set `OFSF_MOD_REALM` and `OFSF_MOD_MODULE` to its registered principal. Set `OFSF_MOD_GAME_SID` to the game server's dedicated Windows identity or enabled SCM service SID. Configure the game server to allow the extension process's own service SID. The extension process checks the pipe server token before sending a ticket. The game still decides who can send, what scope is current, and the committed message ID.

An enabled dedicated Task Scheduler SID is also supported. Set `OFSF_MOD_GAME_EXE` to the game's absolute executable path on a local drive and `OFSF_MOD_GAME_SHA256` to its 64-digit SHA-256 digest. The two values are required together, and both are mandatory with LocalSystem, LocalService, and NetworkService. Update the pin when changing the game executable and restrict writes to its installed version directory to the deployment identity.

On a graceful stop, this role closes admission and gives the session task time to send a terminal packet. A replacement realtime process starts its own room state. Drain rooms before taking over an existing endpoint. For an operational probe, connect to the legacy listener, read `WELCOME` and complete `HELLO` and `PING`. A listening managed socket can stay up while the local game pipe reconnects, so check an actual freshly issued bind ticket to verify the whole managed path.

## Content process

Stage one immutable directory per legacy release. Put the exact author filenames and bytes under its `legacy/` directory. Generate the flat index after validating the intended files.

```text
of-mod-service index-legacy --release-root D:\OF-SF\mods\release-1
of-mod-service content --release-root D:\OF-SF\mods\release-1 --listen 127.0.0.1:10086
```

Use a second listener and directory if another legacy client release needs different bytes at the same path. Keep the original generation available to clients that already fetched its index. The process validates the index and all lengths and digests at startup. On Windows it holds verified files open for shared reading. The content service identity needs permission to read the published directory.

For Launcher downloads add `--http-listen 127.0.0.1:10087` and put HTTPS in front of it. Use `--listen off` for an HTTP-only origin. The content origin reads the presigned `manifests/<realm>/<channel>/current.json` and `current.sig` at startup. The first is the exact signed JSON body and the second contains the lower-case hex P-256 IEEE P1363 signature. Put manifest objects in `objects/<sha256>`. The Launcher verifies the signature with the key delivered through trusted realm configuration. The process verifies object digests and lengths. Its connections share the configured bandwidth cap when using `--bytes-per-second`. Probe an indexed file and validate its response bytes to check the content path.

Build with `cargo build --release -p of-mod-service`. Run the loopback client with `python crates/mod-service/tests/loopback.py path/to/of-mod-service.exe` and run the managed Windows pipe test with `cargo test -p of-mod-service`.

