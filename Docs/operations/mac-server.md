# Mac server runbook

The Mac owns the local SQLite catalog, derivatives, and authenticated gallery
and editorial API. Windows `dmm-organize` publishes `MANIFESTO.json` to OMV;
this runbook covers importing it. It does not copy or delete original media.
The worker pairing section below is LEGACY/EXPERIMENTAL.

## Prerequisites

1. Install Python 3.12 or 3.13 and `uv`.
2. Clone the repository to a stable local path.
3. Create a local `.env` from `.env.example` and set a bootstrap token of at
   least 32 characters.
4. Set `DMM_DATABASE_PATH` to a local path such as
   `~/Library/Application Support/DroneMediaManager/server.sqlite3`.
5. Set `DMM_OMV_ROOT` to the mounted OMV media root. The active database must
   remain outside that root.

## Install the launch agent

From the repository root:

```bash
uv run python scripts/install_macos_launchd.py
```

The installer validates macOS, resolves `uv`, and writes a deterministic
`~/Library/LaunchAgents/com.drone-media-manager.server.plist`. It does not
call `launchctl`, start the server, or stop an existing server. Logs are
configured below `~/Library/Logs/DroneMediaManager`.

Inspect the generated file before loading it:

```bash
plutil -lint ~/Library/LaunchAgents/com.drone-media-manager.server.plist
```

## Migration and start/stop

Run migrations explicitly before the first start or after an upgrade:

```bash
uv run dmm-server migrate
uv run dmm-server run
```

For launchd operation, loading and unloading are deliberate operator actions:

```bash
launchctl bootstrap gui/"$(id -u)" ~/Library/LaunchAgents/com.drone-media-manager.server.plist
launchctl kickstart -k gui/"$(id -u)"/com.drone-media-manager.server
launchctl kill SIGTERM gui/"$(id -u)"/com.drone-media-manager.server
launchctl bootout gui/"$(id -u)"/com.drone-media-manager.server
```

The plist's `KeepAlive` setting is useful for an always-on server, but it is
not a substitute for checking the logs and database revision after restart.
When `DMM_TLS_CERTFILE` is configured, health, gallery, and editorial URLs use
`https://` and the DNS name covered by that certificate. Plain HTTP on the TLS
port returns an empty response; `https://127.0.0.1` may fail hostname validation.

## Pairing the worker

This is LEGACY/EXPERIMENTAL and is not part of the current Windows → OMV → Mac
flow. For new trips, use [windows-organize.md](windows-organize.md).

On Windows, set `DMM_WORKER_BOOTSTRAP_TOKEN` only for the pairing command or
enter it at the hidden prompt. The token is exchanged once for a permanent
worker token stored by the worker credential store. Do not put either token in
shell history or a command-line argument.

## Backup and rollback

From the repository root, use the online SQLite backup command before a
migration or whenever a snapshot is needed. The server may remain running:

```bash
uv run dmm-server backup
# Optional destination (must not already exist):
mkdir -p "$HOME/Backups"
uv run dmm-server backup --output "$HOME/Backups/dmm-before-upgrade.sqlite3"
```

The default file is created next to `DMM_DATABASE_PATH` with a unique timestamp
and suffix. The command reads committed WAL data, verifies the copy with
`PRAGMA integrity_check`, and prints its path, byte count, and SHA-256 hash.
It exits with code 4 on failure and never replaces an existing destination.
Keep the backup on local storage; copy the completed file to other storage if
needed. Keep a copy of the repository and the previous database backup before
migrations. To roll back an application release, stop the service, restore a
known-good database backup if the schema changed, check out the previous
revision, and run the matching `uv sync`; do not delete media or logs as part
of rollback.

To uninstall only the managed launch agent plist:

```bash
uv run python scripts/uninstall_macos_launchd.py --yes
```

This command never unloads launchd and never removes the database, OMV media,
logs, `.env`, or other user configuration. Stop/unload the service explicitly
first when that is desired.

## Logs

- `~/Library/Logs/DroneMediaManager/server.log`
- `~/Library/Logs/DroneMediaManager/server.error.log`

Logs are structured and intentionally omit bearer tokens, credential values,
full GPS tracks, and secret settings. A worker showing `BUSY` indicates a
leased job, not that media processing exists in Phase 0.

## Phase 2A: import the Phase 1 editorial manifest

On the Mac, mount the OMV share so `DMM_OMV_ROOT` points to the directory
containing each trip slug. Keep `DMM_DATABASE_PATH` on local storage. The
normal server settings also require `DMM_WORKER_BOOTSTRAP_TOKEN` (at least 32
characters), even when using the catalog CLI. Set these in the existing
`.env` or export them in the shell. Replace the example mount path below:

```bash
export DMM_OMV_ROOT='/Volumes/OMV/drone-organizado'
export DMM_DATABASE_PATH="$HOME/Library/Application Support/DroneMediaManager/server.sqlite3"
# Set DMM_WORKER_BOOTSTRAP_TOKEN in .env or the environment; do not put its value in shell history.
uv run dmm-server migrate
manifest="$DMM_OMV_ROOT/teste-fase-1/MANIFESTO.json"
uv run dmm-catalog preview "$manifest"
uv run dmm-catalog import "$manifest"
uv run dmm-catalog import "$manifest"
```

`preview` is the dry run and does not write. Both commands print JSON with
trip, schema version, asset counts, conflicts, possible duplicates, and file
availability. The import stores one audit row per accepted execution. Exit
code 2 means invalid/unsupported manifest, conflict, or partial physical
availability. `--verify-hash` after either command checks every media hash,
which can take time for large videos; without it, the CLI still checks that
every physical file exists and is a regular file.

Expected after the first import of the accepted manifest: 1 Trip, 14
CatalogAssets, 18 AssetFiles (5 MP4 originals, 4 SRT, 9 JPG originals),
18 `AVAILABLE`. The second import must report `created_assets=0`,
`created_files=0`, `conflicts=0`, `possible_duplicates=0`.

To check the Mac handoff independently of Windows:

1. Stop or disconnect the Windows machine used for Phase 1. Keep the Mac and
   OMV online.
2. Run `uv run dmm-catalog preview "$manifest" --verify-hash` on the Mac.
   Confirm 18 available, zero missing/unavailable, zero conflicts. This reads
   all 18 files from the Mac's OMV mount and compares their SHA-256 hashes.
3. Check SQLite counts locally:

   ```bash
   sqlite3 "$DMM_DATABASE_PATH" 'SELECT COUNT(*) FROM trips; SELECT COUNT(*) FROM catalog_assets; SELECT COUNT(*) FROM asset_files; SELECT role, COUNT(*) FROM asset_files GROUP BY role; SELECT availability_status, COUNT(*) FROM asset_files GROUP BY availability_status;'
   ```

4. Record mount path, command output, database counts, and whether Windows
   remained off. The Windows acceptance documented in
   `Docs/FASE_2A_CHECKPOINT_2026-09-22.md` does not replace this Mac test.

The new Alembic revision is `0003_catalog`; it adds `catalog_assets`,
`asset_files`, and `manifest_imports` without modifying legacy ingest tables.
`Trip.nas_rel_path` for a newly created trip is the trip slug, matching
`DMM_OMV_ROOT/<slug>`. A same-slug Trip with a different name is a conflict.
A compatible existing Trip retains its `nas_rel_path` to avoid changing legacy
ingest behavior; editorial files are resolved from manifest output paths.
Files from a `PLANNED` asset are `UNVERIFIED`; missing files
are `MISSING`; hash mismatches under `--verify-hash` are `HASH_MISMATCH`. A known mismatch stays unavailable until a successful
new `--verify-hash` run. None are counted as `AVAILABLE`.

## Acesso direto pelo Tailscale

Para uso pessoal, configure `DMM_TAILSCALE_AUTO_LOGIN=true` no `.env`
do Mac e reinicie o LaunchAgent. A galeria e o editorial abrem diretamente
na URL HTTPS do Tailscale. Use a porta do serviço, sem proxy intermediário.
O Mac precisa ter a CLI do Tailscale disponível. Para conferir antes de
ativar, rode na pasta do projeto:

```bash
uv run python -c 'from drone_media_manager.auth.tailscale import read_devices; read_devices()'
```

O painel usa o único perfil existente no catálogo. Se houver mais de um,
defina também `DMM_TAILSCALE_PROFILE` com o nome do perfil desejado.
Quem usa um dispositivo da mesma conta Tailscale do Mac e consegue chegar
ao serviço tem acesso às mídias, aos downloads e à edição desse perfil.
Dispositivos com tags, contas diferentes e conexões pela LAN ficam de fora.
A lista de dispositivos é consultada localmente e mantida por até 15 segundos.

Para voltar à tela de senha, remova a variável de entrada automática ou
defina seu valor como `false` e reinicie o serviço. O perfil e as seleções
são preservados nos dois modos. A autenticação do OMV é independente.

## OMV no editorial do Mac

Para o serviço tentar montar o compartilhamento ao iniciar na sessão do
usuário, configure o arquivo local `.env`. Use o nome DNS do servidor que
o Finder já conhece, sem protocolo, senha, nome de usuário ou caminho.

```dotenv
DMM_OMV_ROOT=/Volumes/VOL1_POOL_SSDs/drone-organizado
DMM_OMV_SMB_HOST=nas.exemplo.local
```

O nome do compartilhamento vem do primeiro diretório depois de `/Volumes`.
No exemplo, a conexão usa `smb://nas.exemplo.local/VOL1_POOL_SSDs`.
Conecte uma vez pelo Finder com esse mesmo endereço e salve a senha nas
Chaves do macOS. Reinicie o LaunchAgent após editar o arquivo. Deixe
`DMM_OMV_SMB_HOST` vazio para desativar a montagem pelo painel.

O indicador na galeria e no editorial é atualizado a cada minuto. Se o
volume cair, abra **Importar e editar** e use **Reconectar OMV**. O Mac
confere o volume e a leitura da pasta por até 30 segundos. Se o Finder
pedir autorização, confirme na conta do Mac que executa o LaunchAgent.
Se o volume já estiver montado, confira o caminho e as permissões.

A lista prioriza manifestos novos, modificados desde a última importação
ou cuja última importação foi parcial. A comparação usa o SHA-256 do
manifesto. A simulação e a importação continuam manuais.

## Recovery after a power outage

Use the existing installation and mounts. A reboot alone does not require another catalog import.

1. Confirm `/Volumes/SSDMacbook` is mounted. If absent, inspect `diskutil list external physical` and restore the SSD mount before starting the service. The checkout and SQLite database live there.
2. If `/Volumes/VOL1_POOL_SSDs` is absent, reconnect the configured OMV share in Finder using its saved SMB address. Enter SMB credentials in the Mac UI. Confirm `/Volumes/VOL1_POOL_SSDs/drone-organizado/teste-fase-1/MANIFESTO.json` exists; do not create an empty substitute directory under `/Volumes`.
3. From the checkout, verify SQLite integrity:

   ```bash
   db=$(uv run python -c 'from drone_media_manager.config import get_server_settings; print(get_server_settings().database_path)')
   sqlite3 "$db" 'PRAGMA integrity_check;'
   ```

   The expected result is `ok`.

4. Check the existing job with `launchctl print "gui/$(id -u)/com.drone-media-manager.server"` and `curl -fsS https://NOME_DNS_DO_CERTIFICADO:8000/health`. If it has not recovered after both volumes are ready, restart it with `launchctl kickstart -k "gui/$(id -u)/com.drone-media-manager.server"`.
5. Recheck all 18 media files from the Mac's OMV mount:

   ```bash
   root=$(uv run python -c 'from drone_media_manager.config import get_server_settings; print(get_server_settings().omv_root)')
   uv run dmm-catalog preview "$root/teste-fase-1/MANIFESTO.json" --verify-hash
   ```

   This preview is read-only.
