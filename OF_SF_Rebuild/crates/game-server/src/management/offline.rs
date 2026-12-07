use anyhow::{bail, ensure, Context, Result};
use serde_json::json;
use sqlx::{Connection, PgConnection};
use std::{
    env,
    ffi::OsString,
    fs::{self, File, OpenOptions},
    path::{Path, PathBuf},
    process::{Command, Stdio},
};
use url::Url;

pub(super) const OPERATIONS: &[(&str, &str)] = &[
    (
        "rules.set",
        "Change range, identity and gameplay rules while the realm is stopped.",
    ),
    (
        "state.backup",
        "Back up the stopped realm database to a new custom-format PostgreSQL archive.",
    ),
    (
        "state.restore",
        "Restore a trusted realm archive into an empty stopped PostgreSQL database.",
    ),
];
pub(super) fn contains(op: &str) -> bool {
    OPERATIONS.iter().any(|(name, _)| *name == op)
}
fn tool(name: &str) -> PathBuf {
    let mut file = PathBuf::from(name);
    if cfg!(windows) {
        file.set_extension("exe");
    }
    env::var_os("OFSF_PG_BIN")
        .map(PathBuf::from)
        .unwrap_or_default()
        .join(file)
}
fn command(name: &str, dsn: &str) -> Result<Command> {
    let mut uri = Url::parse(dsn).context("invalid PostgreSQL URI")?;
    ensure!(
        matches!(uri.scheme(), "postgres" | "postgresql"),
        "expected PostgreSQL URI"
    );
    let mut cmd = Command::new(tool(name));
    if let Some(password) = uri.password() {
        let password = percent_encoding::percent_decode_str(password)
            .decode_utf8()
            .context("invalid URI password encoding")?;
        cmd.env("PGPASSWORD", password.as_ref());
        uri.set_password(None)
            .map_err(|_| anyhow::anyhow!("invalid URI credentials"))?;
    }
    let options: Vec<_> = uri
        .query_pairs()
        .map(|(key, value)| (key.into_owned(), value.into_owned()))
        .collect();
    uri.set_query(None);
    for (key, value) in options {
        match key.as_str() {
            "password" => {
                cmd.env("PGPASSWORD", value);
            }
            "sslpassword" => bail!("use a password agent for encrypted PostgreSQL client keys"),
            _ => {
                uri.query_pairs_mut().append_pair(&key, &value);
            }
        }
    }
    cmd.env_remove("OFSF_DATABASE_URL")
        .env_remove("OFSF_OPERATOR_DATABASE_URL")
        .env_remove("OFSF_ADMIN_INITIAL_PASSWORD")
        .env_remove("OF_ADMIN_TOKEN");
    cmd.arg("--no-password").arg("--dbname").arg(uri.as_str());
    Ok(cmd)
}
struct Stage(PathBuf);
impl Drop for Stage {
    fn drop(&mut self) {
        let _ = fs::remove_file(&self.0);
    }
}
fn dump(dsn: &str, target: &Path) -> Result<()> {
    ensure!(!target.try_exists()?, "destination archive already exists");
    let parent = target
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    let path = parent.join(format!(
        ".ofsf-backup-{:032x}.partial",
        rand::random::<u128>()
    ));
    let mut options = OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    let handle = options.open(&path)?;
    let stage = Stage(path);
    let status = command("pg_dump", dsn)?
        .args(["--format=custom", "--no-owner", "--no-privileges"])
        .stdin(Stdio::null())
        .stdout(Stdio::from(handle.try_clone()?))
        .status()
        .context("could not run pg_dump; install PostgreSQL client tools or set OFSF_PG_BIN")?;
    ensure!(status.success(), "pg_dump failed");
    handle.sync_all()?;
    drop(handle);
    fs::hard_link(&stage.0, target)
        .context("could not publish complete archive without replacing destination")?;
    Ok(())
}
fn restore(dsn: &str, source: &Path) -> Result<()> {
    let source = source.canonicalize()?;
    ensure!(source.is_file(), "archive is not a regular file");
    let list = Command::new(tool("pg_restore"))
        .arg("--list")
        .arg(&source)
        .stdin(Stdio::null())
        .output()
        .context("could not run pg_restore; install PostgreSQL client tools or set OFSF_PG_BIN")?;
    ensure!(
        list.status.success()
            && String::from_utf8_lossy(&list.stdout)
                .lines()
                .any(|line| line.contains(" TABLE public of_native_players ")),
        "expected a PostgreSQL custom-format native realm archive"
    );
    let mut signature = [0; 5];
    std::io::Read::read_exact(&mut File::open(&source)?, &mut signature)?;
    ensure!(
        &signature == b"PGDMP",
        "expected PostgreSQL custom-format archive"
    );
    let status = command("pg_restore", dsn)?
        .args([
            "--single-transaction",
            "--exit-on-error",
            "--no-owner",
            "--no-privileges",
            "--no-tablespaces",
        ])
        .arg(source)
        .stdin(Stdio::null())
        .status()
        .context("could not run pg_restore")?;
    ensure!(status.success(), "pg_restore failed");
    Ok(())
}
pub(crate) async fn offline_command(mut args: impl Iterator<Item = OsString>) -> Result<()> {
    let op = args
        .next()
        .and_then(|v| v.into_string().ok())
        .context("expected state.backup or state.restore")?;
    if matches!(op.as_str(), "issue-profile" | "export-player") {
        return super::profile_issue::command(args).await;
    }
    ensure!(contains(&op), "unknown offline operation");
    if op == "rules.set" {
        ensure!(
            args.next().as_deref() == Some(std::ffi::OsStr::new("--settings")),
            "expected --settings JSON_FILE"
        );
        let path = PathBuf::from(args.next().context("expected JSON file")?);
        ensure!(args.next().is_none(), "unexpected arguments");
        return super::rules::offline(&path).await;
    }
    ensure!(
        args.next().as_deref() == Some(std::ffi::OsStr::new("--archive")),
        "expected --archive PATH"
    );
    let archive = PathBuf::from(args.next().context("expected archive path")?);
    ensure!(args.next().is_none(), "unexpected arguments");
    let dsn = env::var("OFSF_DATABASE_URL").context("set OFSF_DATABASE_URL")?;
    let mut lock = PgConnection::connect(&dsn)
        .await
        .context("connect to selected realm")?;
    let held: bool = sqlx::query_scalar("SELECT pg_try_advisory_lock(6177445104)")
        .fetch_one(&mut lock)
        .await?;
    ensure!(
        held,
        "stop the realm before executing offline management operations"
    );
    let database: String = sqlx::query_scalar("SELECT current_database()")
        .fetch_one(&mut lock)
        .await?;
    let target = archive.clone();
    if op == "state.backup" {
        let known: bool =
            sqlx::query_scalar("SELECT to_regclass('public.of_native_players') IS NOT NULL")
                .fetch_one(&mut lock)
                .await?;
        ensure!(known, "selected database does not contain a native realm");
        tokio::task::spawn_blocking(move || dump(&dsn, &target)).await??;
    } else {
        let empty:bool=sqlx::query_scalar(include_str!("../empty_database.sql")).fetch_one(&mut lock).await?;
        ensure!(empty, "restore requires an empty destination database");
        tokio::task::spawn_blocking(move || restore(&dsn, &target)).await??;
    }
    sqlx::query("INSERT INTO of_native_management_audit(actor,operation,uid,outcome,detail) VALUES('db:'||session_user,$1,NULL,'complete','')")
        .bind(&op).execute(&mut lock).await?;
    println!(
        "{}",
        json!({"apiVersion":"overfield.admin/v1","ok":true,"result":{"archive":archive,"state":database,"operation":op}})
    );
    lock.close().await?;
    Ok(())
}
