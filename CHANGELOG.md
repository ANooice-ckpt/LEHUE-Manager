# Changelog

## 0.9.1 · 未发布

- 主试端、被试端和公开首页统一使用 LEHUE L4-C「侧光」标识与 AN Lab 曜石鸢尾主色（`#232333`）。采集横条保留缺项、待核对和暂停提示。
- 移除被试批次字段及其筛选和统计。升级时删除研究库中的历史批次值，旧版数据导入不再写入该字段。
- 预约可自动分配三位编号，默认由当前账号负责。改期保留天数并同步设备预计归还日。现场领取和配送分别处理。
- 导入来源沿用 S0。发机和启动仅核对本次准备中尚未确认的项目。个人报告意向读取 S2，人工更正和实际交付记录优先。
- 精简工作台、核查和导出页的常驻说明。导出字段解释按需展开，晨表待收数量覆盖关窗后尚未交回的问卷。
- 增加隔离的本机合成演示，覆盖设备交接、异常跟进、问卷与日记、GPS、光谱逐小时核查和收尾。
- 主试工作台整合阶段人数、全组收件进度和按暴露日排列的回执。点色块可查当日明细和登记异常，GPS 回传与每日覆盖分别展示。
- 招募、被试、设备列表优先显示当前操作。维修和停用统一显示为“暂不可用”，保留历史状态和取数校验。每日核查、异常记录与原件查询集中在“核查与异常”。
- 候选人拒绝参加后，主试无法通过旧窗口赋号。本人主动重新同意时可单独登记，保留历次联系结果。
- 起床后补填昨晚问卷时，保留已记录的即时答案和时刻，允许跳过未测的即时项。晨表尚未提交时也可补填。
- 光谱解析器 `light-v7` 区分纯日期和真实零点，改进宽表 TXT 分隔符识别。有效样本门槛不变，历史结果不自动重算。
- 单人矩阵与 PI 对账按正式采集和设备交接的实际时间判断设备归属。原始时刻不全时标记待核对。
- 被试在联系后先交卷，原认领人仍能登记已发生的联系。回执到达后不再提供该问卷的催补话术。
- 状态包检查与恢复在替换现场数据前拒绝时区缺失或与目标环境不一致的包。升级前备份并在隔离副本中核对恢复。

## 0.9.0 · 2026-12-21

- 主试首页按研究时区汇总当日问卷、光谱和设备待办。增加单人采集矩阵、主试认领和跟进记录、PI 逐日对账导出。日记仍为选填。
- 招募增加来源与批次统计、回访和报告交付登记。保留负责人及 RA 对可联系候选手机号的访问。明确拒绝和未满 18 岁的未赋号记录仅作参考。
- 手机预检可先于发机。增加入组材料核对、准备阶段换机重测、运行中换机核验、回收后 AX3 取数与整备登记。
- 每日 QC 显示采样间隔、跨小时缺口与首末日边界，区分人工归档和自动消除的异常。复制催补内容前重新核对回执与暂停状态。
- 升级前备份运行资料，在隔离副本演练迁移与恢复。升级不会批量重算历史原件。见[主试工作指南](docs/16_WORKBENCH.md)。

## 0.8.0 · 2026-12-21

- 晨起先记录即时困倦，保留六项体验。晚表改为清醒期佩戴异常和次晨起床约束。新增答题时点与错窗标记，保留旧版问卷和日记。S2 简化没有变化时的填写。
- 支持 Android 0.9.0 的通知直达、已答停止和暂停联系。首日、跨午夜和收尾分别提示，连接后由参与者选择开启。
- 活动日记优先填写户外和乘车，继续保留1小时汇总与次晨补记。通勤须确认，短时外出不沿用。区分无、记不清和未报。
- 修正筛选映射，短测核对时间、光谱和采样间隔。新增PI问卷导出与逐小时光谱质控。升级前请备份实际运行数据库和原件，在隔离环境验证升级。

## 0.7.0 · 2026-12-21

- 在睡前和次晨主问卷之后提供独立的选填活动日记。支持沿用本人上一个已记录的工作日、调整时段、补记短时户外、核对小时分布和跨午夜记录。
- 新建 `activity_diaries` 表并保留现有 `formal_v1` 答卷。主试可按被试查看，PI 可导出原时段和逐小时统计。日记不加入有效日、补贴或收尾门槛。
- 旧 Android 版本需使用手机浏览器打开同一研究链接或更新到 0.8.0，原任务仍可照常操作。

## 0.6.0 · 2026-12-21

### 移动端联调和光谱补传

- 合并此前本地完成的现场流程、日核查和灾备更新。升级前请阅读 docs/09 和 docs/10，先在 TEST 验证已有数据库和存储。
- Portal 按被试、教学阶段及暴露日展示尚待确认的 OSS 原件。上传已完成但响应丢失时可以直接继续确认。服务端复用原有摘要校验和去重流程，未完成的文件仍需重传。
- 文件选择时按服务器上限提示，上传中锁定任务。检查回执已收到但任务列表刷新失败时，明确提示无需再传。
- 修复部署冒烟测试依赖公开健康检查旧字段的问题。PI 登录后核对目标环境和光谱存储配置，通过后才轮换合成被试的 GPS 凭据和门户链接。

### 2026-12-13 现场中断与操作纠错

- 区分提前结束、立即退出和强制结题。新增按人或按日暂停催补，保留真实缺项。提前结束涉及后续已有资料时需再次核对日期。
- 主试表单核对记录版本，防止覆盖其他主试的操作。多套设备分别回收，旧页面不能确认下一次发放的归还。
- 迟到教学定位、未来时间、旧教学原件、放弃后的错日重传、问卷多标签冲突分别处理。详见 [现场操作说明](docs/10_FIELD_INTERRUPTION_HANDLING.md)。

### 2026-12-12 采集可靠性与模块整理

- 共用实验日程和教学判定，锁定按计划结束的最后暴露日。增加外部 S1 核对留痕、换机历史冲突检查和发放时的仪器序列号。
- Lighting 升级为 `light-v5`，校验时间、样本与光谱，隔离直传暂存和正式原件。支持继续确认、记录原因后停止跟进和同文件重试。
- GPS 归档可补写，保留无效事件及冲突提示。新增教学标记、覆盖统计缓存、问卷回执与加密草稿，以及后台任务结果。
- State Bundle 为两库和 GPS 归档取一致快照，校验关联和文件摘要，支持可选 OSS 原件核验及离线恢复中断后重试。
- 拆分候选、日程、设备、GPS 归档、光谱解析、每日核查和主试端脚本。升级限制和验收见 [运行说明](docs/09_ROBUSTNESS_AND_RECOVERY.md)。

- Fix the pre-freeze P1 device flows: require an explicit physical disposition when cancelling preparation, synchronize cancelled-participant returns without overwriting a newer assignment, allow returned faulty packs to enter repair/disabled directly, and prefill/preserve device serials during edits.
- Record actual replacement date/time separately from registration time; reject future and inverted handovers and preserve both devices' use on the handover day.
- Require newly recorded, timely GPS teaching points; show readable short Lighting tests as passed. Stop new-recording prompts after the planned final day even before Admin ends exposure, and expose older missing tasks in a dated, collapsed Portal section.
- Make identical questionnaire retries return the original submission without overwriting answers; preserve success when the following Portal refresh fails. Normal closeout now checks final questionnaires/Lighting and pending uploads; forced closeout records unresolved items and warns that further submissions will be sealed.
- Fix candidate action filtering and bind contact actions to candidate UID. Reject cross-source S0 reassignment and stop matching manually corrected contacts through stale raw-import aliases.
- Validate backup credential decryptability, validate incoming state before touching current state, and preserve unusable current databases as a clearly marked raw directory when creating a normal rollback is impossible. Apply backup bucket isolation checks to local Lighting configurations too.
- Label first-day GPS boundary-only shortfalls for operator review and exclude them from participant contact reminders; keep the complete-day count and the 7200 / 6480 Lighting standard unchanged.

- Close three further pre-freeze P0 gaps: a Lighting raw file cannot complete two study days, a candidate cannot receive a second participant ID, and ordinary date edits cannot reopen ended exposure. Preserve same-day upload retries, clearly wrong-day raw evidence and correct-day resubmission, and extensions made before exposure ends.
- Lock ended-exposure dates in Admin while retaining notes/RA edits; omit disabled dates from edit requests. Candidate binding constraints preserve historical conflicts for manual review instead of merging or deleting research records.
- Fixed pre-freeze P0 failures: explicit questionnaire dates survive closeout and restart; final morning opens the next day and missing evening remains fillable. Legacy morning migration runs only when adding the missing calendar column.
- Keep GPS credentials usable during closeout for recorded-in-period backlog (OwnTracks and Traccar); post-exposure points are acknowledged without storage, and final completion revokes access.
- Keep the 7200-sample / 6480-valid-sample Lighting standard. Standardize every formal day on next-morning local save → new recording and Bluetooth disconnect → upload and morning questionnaire; Admin and Portal retain yesterday's upload target all day.
- Reject explicit Lighting filename identity/date conflicts; exclude teaching files and known assignment errors from formal completion; choose a correct eligible reupload over a larger wrong-day file. Direct-upload duplicates return the existing QC result, and reopening an upload task clears the old selection.
- Scope S0 sequence matching and snapshot retirement by questionnaire source ID; ambiguous or conflicting contacts roll back the whole import, including same-batch matches.
- Bind OSS buckets and PROD credentials to the selected environment; require distinct TEST/PROD bucket declarations. See `docs/08_PRE_FREEZE_P0.md` before upgrading existing OSS/PROD configuration.
- Disable online State Bundle restoration. The TEST/PROD restore script stops and checks the API before replacement, preserves rollback and restarts only after success.

- Added dynamically generated iOS and Android OwnTracks `.otrc` downloads in Admin and Participant Portal. Both use the participant's current GPS credential and configured public domain without persisting plaintext configuration files; Portal highlights the S0-known phone platform and includes concise GPS/Lighting tutorials.
- Added a minimal, mobile-friendly public academic landing page for the Light Exposure Histories in Urban Environments (LEHUE) study, with participant access guidance and Tsinghua research-team contact information.
- Reduced public `/health` output to a status-only probe and removed the environment response header so public endpoints no longer disclose operational metadata.
- Closeout is now two-step: end formal exposure, retain Portal access for the final morning/S2/makeup, then complete or force-close with a recorded reason.
- Added preparation cancellation and lawful early termination while preserving acquired data and device return facts.
- Removed the S1 onboarding questionnaire from LEHUE; it is completed externally in Wenjuanxing. Ready now requires only a real GPS return and a parser-readable Lighting test with actual records, with no formal-day duration or coverage threshold. Existing historical S1 response rows are ignored.
- Device replacement now works in preparation, Ready, and active running phases; formal start no longer accepts a silent pack override.
- Running `start_date` is locked in ordinary edits; end dates remain adjustable until exposure ends, after which both dates are locked.
- Participant Portal offers prior-day Lighting reupload when the best raw is insufficient, unreadable, or clearly short.
- Admin Lighting follows the previous-day morning upload target; charging remains a reminder without a false confirmation record.
- Added a minimal candidate contact-log workflow and lightweight Ready-dialog polling.

- Update S0 import and candidate controls to the August 12 recruitment form:
  structure demographics/schedules, exposure-mechanism variables, commute and
  participation operations; derive the fixed-position/daylight four-quadrant
  category and retire `light_type` from active use without dropping the column.

- Unify Admin backup downloads, portable TEST snapshots, and timed OSS backups
  as one State Bundle containing both SQLite databases, GPS raw, manifest, and
  credential metadata while retaining Lighting as canonical OSS references.
- Validate ZIP/SQLite/version/environment and Lighting portability before
  restore, create a rollback bundle, and re-encrypt imported credentials with
  the target server key without replacing infrastructure configuration.

- Restrict GPS ingest to running participants and make study lifecycle changes
  explicit: scheduled → running → completed, with atomic device return and GPS
  credential deactivation while the completed Portal remains read-only.
- Use the configured study timezone for Admin defaults, return HTTP 503 when the
  database health check fails, and run the existing idempotent Daily QC hourly.
- Put the existing dynamic OwnTracks configuration in the Participant Portal,
  attach Portal links to QC/incident contact text, and remove the unimplemented
  personal-report and non-acquisition cohort placeholders.
- Generate a non-persistent Onboarding Card when a study starts, including the
  existing Portal/GPS credentials, study dates, devices, copyable fixed contact
  text, and an official OwnTracks HTTP `.otrc`/inline configuration.
- Add a lightweight participant “My Study / Help & Settings” view using existing
  study, device, Study Day and GPS state, plus fixed operational tutorials.
- Add copyable fixed-context contact text to onboarding, daily QC and incidents;
  no messaging workflow or additional stored state is introduced.
- Portal assignment remains canonical. Explicit project-format filename identity/date conflicts are rejected; generic filenames remain provenance. Unreadable, insufficient or clearly wrong-day content is retained as raw, with QC preventing it from counting as completed acquisition.
- Reuse reliably parsed Lighting record dates to flag an incorrect starting day
  or records extending beyond the following day, while allowing normal midnight
  crossover. Preserve uncertain timestamps for existing QC/manual review.
- Build and health-probe the current candidate API image before replacing a
  running ECS container; validate the configured Fernet key with Fernet itself.
- Preserve existing PI accounts during upgrades and refuse to replace an
  invalid encryption key when runtime data already exists.
- Make the deployment smoke test self-contained, stage-oriented, and able to
  isolate internal RAM Role SDK writes from public V4 presigned PUT failures.
- Pin `Content-Type` in OSS V4 PUT signatures and report sanitized OSS error
  fields without exposing presigned queries or credentials.

## v0.5.5 - ECS deployment closeout

- Fail application startup when `CREDENTIAL_ENCRYPTION_KEY` is missing or invalid;
  Web Admin credential actions now surface backend failures explicitly.
- Add minimal ECS setup/doctor and a TEST-only real HTTPS/GPS/Portal/RAM Role/OSS
  presigned-upload smoke test. Server-internal keys are generated automatically.
- Remove the administrator from the versioned TEST seed while preserving its
  other synthetic data.
- Add portable TEST snapshot export/restore with automatic rollback, compatibility
  checks, GPS raw and Lighting OSS references; PROD restore is forbidden.

## 0.5.4 - 2026-08-11

- Added a unified participant credential dialog for viewing and copying the OwnTracks endpoint, username/password and participant portal link at any time.
- Kept the existing salted hashes for authentication and added Fernet-encrypted recoverable copies in the same two existing tables; no new table was introduced.
- Added one-click GPS password and portal-link rotation. Credentials created before v0.5.4 require one reset before they become recoverable.
- Added automatic SQLite column migration, audit events for credential viewing/rotation and local encryption-key setup.

## 0.5.3 - 2026-08-10

- Added a Git-versioned, synthetic-only `server/test_seed` baseline while keeping mutable `data/test` and all `data/prod` state ignored.
- TEST installs the baseline when both runtime databases are absent or contain no records; existing TEST activity is never overwritten.
- PROD returns before inspecting or copying TEST seed data, and automated tests explicitly disable seed installation.
- Included the seed in Docker images so a fresh TEST server obtains the same simulated starting state after `git pull` and build.

## 0.5.2 - 2026-08-10

- Added mandatory per-start runtime selection between `TEST` and `PROD`; the choice is process-scoped and cannot be changed from the Web UI.
- Split all mutable state into physically separate `data/test` and `data/prod` trees, including both SQLite databases plus raw GPS and Lighting files.
- `LEHUE_ENV` is intentionally ignored in `.env`, so every real server start must explicitly select an environment again.
- Windows startup now prompts for TEST/PROD and requires an extra `PROD` confirmation before formal-study writes.
- Docker deployment refuses to start unless `LEHUE_ENV=test` or `LEHUE_ENV=prod` is supplied; added a small Linux/Docker startup helper.
- Root/health responses and service metadata expose the locked runtime environment for diagnostics.

## 0.5.1 - 2026-08-10

- Replaced the temporary daily questionnaires with the two formal morning and bedtime forms supplied for the study.
- Moved versioned form definitions and validation into an independent, FastAPI/database-free questionnaire module with stable coded answers.
- Kept participant ID, date and Study Day server-bound instead of asking participants to re-enter them.
- Rendered each questionnaire as one mobile-friendly scrolling page with no pagination, including discrete seven-point scales, exclusive multi-select handling and a complete device-status matrix.
- Added definition/validation tests and participant-portal integration coverage for both formal forms.

## 0.5.0 - 2026-08-10

- Migrated the field-tested ANOLighting V5 Lighting parser and acquisition-QC rules: 7,200 expected records, 90% valid threshold, saturation exclusion, both repeated-key and tabular CSV/XLSX/TXT layouts, and best-file selection per participant/day.
- Added token-bound Lighting upload to the Participant Portal and an RA backfill API; raw files live under `raw/lighting`, while parser/QC metadata stays in the existing operations SQLite database.
- Added a derived daily acquisition-QC view using the V5 exposure-day rule (evening questionnaire + Lighting + GPS + next-morning questionnaire), with one-click incident synchronization and `valid_days` refresh.
- Added S0 Wenjuanxing CSV/XLSX cumulative import with stable merging by sequence/phone/WeChat, willingness filtering, manual-correction preservation, import deduplication, and original-file storage in the identity database.
- Expanded V5 state migration to retain candidate raw rows, final-morning/close fields, idempotent operational upserts, and optional raw Lighting import.
- Added read-only historical compatibility tooling. All 26 cached Lighting summaries in the V5 test corpus match the new parser exactly.

## 0.4.0 - 2026-08-10

- Added a token-based Participant Portal at `/p/<token>` inspired by the existing ANOLighting participant task console.
- Added one-click participant portal link generation/rotation from the Web Admin; the participant ID is not embedded in the URL.
- Added native LEHUE morning/evening test questionnaires with automatic participant identity, local date and Study Day binding.
- Added a single `questionnaire_responses` table; questionnaire definitions remain code-configured in v0.4 to avoid over-engineering.
- Added GPS last-seen status and daily questionnaire completion to the participant portal and Admin subject/dashboard views.
- Reclassified Questionnaire from Wenjuanxing manual import to a native connected LEHUE data source.
- Added automatic in-place SQLite migration for portal token fields, preserving existing v0.3.x data.
- Included questionnaire response counts/content in the existing consistent system-state backup.
- Added participant portal integration tests and database migration checks while retaining GPS/Admin tests.

## 0.3.1 - 2026-08-10

- Replaced command-line-first account bootstrap with a browser first-run setup flow.
- Public deployments require the server ADMIN_TOKEN for the one-time first PI bootstrap; after the first account exists, bootstrap is permanently closed.
- Added PI-only Web account management: create PI/RA accounts, disable/enable accounts and reset passwords.
- Added PI-only one-click system-state backup using SQLite online backup; active web sessions and raw/gps JSONL mirror are excluded.
- Added tzdata as a runtime dependency and Windows timezone diagnostics for Asia/Shanghai.
- Expanded tests for public-bootstrap protection, PI/RA permission boundaries and backup generation.

## 0.3.0 - 2026-08-10

- Added a simple Web Admin while keeping scientific analysis local.
- Preserved the V5 operational flow: candidate → participant ID/schedule → device pack → running → incident handling.
- Added dashboard, subjects, candidates, device packs, incidents, data sources and architecture views.
- Added PI/RA accounts, HttpOnly sessions, CSRF checks, security headers and audit logging.
- Split identity/contact data into `lehue_identity.sqlite3`; operational/GPS data remain in `lehue.sqlite3`.
- Added one-time OwnTracks credential creation from the Web Admin.
- Added V5 `state.json` operational migration script.
- Added tests for Web Admin workflow while retaining GPS API tests.

## 0.2.2 - 2026-08-10

- Fixed missing `pytest` dependency in Windows setup.
- Split runtime and development dependencies.
- Disabled pip package caching during setup to reduce system-drive usage.
- Added strict native-command exit-code checks and post-install import verification.
- Added startup dependency preflight with actionable error messages.
- Added `windows_doctor.ps1` environment diagnostics.
- Moved application version out of `.env` into code so old local deployment configuration cannot report a stale version.

## 0.2.1 - 2026-08-10

- Rebranded project/runtime identifiers from LightTrace to LEHUE.
- Added repository-root `.env` loading for non-Docker local development.
- Added Windows setup/start/test helper scripts.
- Added study-local calendar-day QC using `Asia/Shanghai` by default while retaining UTC storage.
- Exposed OwnTracks device identifier in GPS QC/export.

## 0.2.0

- First FastAPI/SQLite/OwnTracks GPS prototype with authentication, raw JSONL mirror, QC and CSV export.
