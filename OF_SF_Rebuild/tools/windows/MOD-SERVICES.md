# Windows Mod services

Run service operations in elevated Windows PowerShell 5.1 or newer. Fill in a copy of [mod-services.example.json](mod-services.example.json) with reviewed paths, endpoint bindings, IDs, executable hashes and the actual task SID. Verify that the public legacy bindings match the two existing listeners. Choose unused loopback preview, HTTP and WebSocket ports. The config lists a public verification key. Keep its signing key outside every served and staging directory.

## Verify the live Game identity

Use the native Game listener's owning process ID and its actual executable path. Querying a token requires an operator context with access to the Game task process and token. If the process denies an administrator query, use the existing SYSTEM administration channel.

```powershell
.\Get-GameModTaskSid.ps1 -GameProcessId 1234 -GameExe 'D:\OverField_Server\current\of-game-server.exe'
.\Manage-ModServices.ps1 -Config .\reviewed-mod.json -Action Plan
```

The lookup requires the exact executable image, LocalService TokenUser and one enabled Task Scheduler group. On Windows builds that support it, `schtasks.exe /ShowSid /TN "\OF_SF-Realm"` supplies the configured SID for comparison. The SID in an active process token verifies what actually ran. `GameTaskXml` exports an original XML and a candidate changing an explicitly disabled process task SID to `Unrestricted`. It skips a task with the equivalent default or explicit enabled configuration. Review those settings separately before restarting the Game task.

The `Plan` command reports the two SCM service SIDs and the Game-side `OFSF_MOD_PIPE`, `OFSF_MOD_REALM`, `OFSF_MOD_MODULE`, `OFSF_MOD_SERVICE_SID` and `OFSF_MOD_CAPABILITIES=chat.public.send` values. The realtime worker uses its dedicated SCM SID for the pipe. It verifies the active Game task SID and the configured image path and digest on the other side. The content worker runs under its own virtual service account and serves a separate read-only directory. The Game process grants the realtime SID narrowly scoped query access to its own process and token. Point the authenticated TLS gateway's managed-mod routes at `realtimeWs` and `contentHttp` after checking readiness.

The content worker checks the metadata of every ancestor for reparse points during startup. Where protected parent directories lack that access, grant the dedicated content service SID `ReadAttributes` and `Traverse` on the specific ancestors after operator review. The command adds non-inheriting entries and saves an ACL journal alongside the release. On decommission, stop the content worker and use the same directory list with `-Action Restore` to restore the journaled DACLs.

```powershell
$ancestors = @('D:\OverField_Server','D:\OverField_Server\mod-services','D:\OverField_Server\mod-services\reviewed-release')
.\Set-ModContentAncestorAccess.ps1 -Config .\reviewed-mod.json -Ancestor $ancestors -Action Grant
```

## Stage and switch the legacy listeners

Run the preview operations while the old services still own the public ports. Independently verify the signed generation on the publishing workstation, then copy that generation and the public point. Record the verified manifest SHA-256, numeric sequence and release ID in the operator config. `Prepare` uses Windows CNG to verify the P-256 P1363 signature and checks the manifest and each content object before and after copying. [Publisher procedure](../../crates/mod-service/PUBLISHING.md)

```powershell
.\Manage-ModServices.ps1 -Config .\reviewed-mod.json -Action Prepare
.\Manage-ModServices.ps1 -Config .\reviewed-mod.json -Action Install
.\Manage-ModServices.ps1 -Config .\reviewed-mod.json -Action Probe -Role content
.\Manage-ModServices.ps1 -Config .\reviewed-mod.json -Action Probe -Role realtime
```

Verify managed content over the Game's TLS hostname and bind through the Launcher to an online test role before advertising the managed release. At the scheduled cutover, run each role independently. The operation records the old task settings, waits for the requested public port to become free, and uses the new SCM process for that port. It restores the legacy task if the new protocol probe fails.

The Launcher uses the existing TLS ACCOUNT preamble and one of two exact POST paths, `/local/v1/accounts/mod-bind` and `/local/v1/accounts/mod-revoke`. The Launcher keeps its resume credential and sends the managed Mod only the one-use public-chat ticket. Verify that the current character can opt in, send in its present public channels, revoke access, and rebind after a reconnect with a new session generation.

```powershell
.\Manage-ModServices.ps1 -Config .\reviewed-mod.json -Action Cutover -Role content
.\Manage-ModServices.ps1 -Config .\reviewed-mod.json -Action Cutover -Role realtime
```

For a rollback, turn off managed discovery at the Game entrypoint and restore the old compatibility listeners with the cutover record. The script restores each old task's saved enabled/running state and leaves the replacement service configured for manual preview. Keep the records and both release directories until the rollout is verified. Use `RemovePreview` for a fresh preview that has never entered cutover.

```powershell
.\Manage-ModServices.ps1 -Config .\reviewed-mod.json -Action Rollback -Role realtime
.\Manage-ModServices.ps1 -Config .\reviewed-mod.json -Action Rollback -Role content
```
