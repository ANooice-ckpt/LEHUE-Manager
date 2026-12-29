# LEHUE-Manager v0.9.1

主试上班先看[现场工作台与采集矩阵](docs/16_WORKBENCH.md)，再按需查看[招募与回访](docs/RECRUITMENT.md)、[手机预检与设备交接](docs/15_DEVICE_CHECKS.md)和[每日质控](docs/12_PILOT_QC.md)。负责人和研究助理均可查看可联系候选的手机号。研究数据导出仍限 PI。

LEHUE Mobile Android 0.9.0 联调时使用的 Manager 提交记录在移动端仓库的 `scripts/manager-revision.txt` 中。部署时完整检出本仓库，保留 `server/app/web/admin_scripts.json` 和其中列出的脚本。部署配置、运行库和对象存储均独立维护。

本版使用 [formal_v2 问卷](docs/06_FORMAL_DAILY_QUESTIONNAIRES.md)和 [activity_v2 日记](docs/11_ACTIVITY_DIARY.md)。睡前改问佩戴异常与次晨起床约束，晨起六项体验保留。Android 端经用户选择后按研究日期和完成回执提醒，Manager 的暂停联系状态会在下次联网核对后生效。教学文件格式和逐小时质控见[试点核验](docs/12_PILOT_QC.md)。

新增[选填活动日记](docs/11_ACTIVITY_DIARY.md)。提交睡前问卷后可按时段记录，次晨交完晨间问卷可以补记。主试在被试列表查看，PI 在「系统」下载原始日记和逐小时数据。跳过日记不影响问卷进度、有效日、结题或补贴。

光谱仪在本地独立记录。次晨先用厂商应用将昨天的完整原件保存到手机，再开始当天记录，最后一天次晨只保存。打开对应暴露日任务，选择原件并保持页面打开。若手机在上传后断网，重新打开该任务，先点“继续确认”。服务端会检查暂存的文件，确认缺失或不完整后再选择原件重传。出现“需核对”时保留文件并联系主试。上传回执与有效光谱日分开判定。

现场操作请先看 [临时中断、提前结束与立即退出](docs/10_FIELD_INTERRUPTION_HANDLING.md)。部署、迁移和故障演练见 [采集鲁棒性与恢复验收](docs/09_ROBUSTNESS_AND_RECOVERY.md)。

准备阶段由真实 GPS 回传和通过格式及采样间隔检查的 Lighting 短测共同自动触发 Ready。短测不要求全天记录量。入组问卷使用外部问卷星，不在 LEHUE Portal 填写。正式开始后 `start_date` 锁定。结束时先固定最后 exposure day 并进入 `awaiting_final_morning`，Portal 继续开放最终晨间、S2 与必要补传，完成后才正式 `completed`。设备始终按 `returning → returned → available` 的物理事实流转。Lighting 正式 raw 通过 Portal 直传私有 OSS；文件名仅作 provenance，归属以 Portal token 与明确任务为主。

**LEHUE = Light Exposure Histories in Urban Environments**

ECS 首次部署、doctor、真实 smoke test 和可移植 State Bundle 见
[`docs/07_ECS_DEPLOYMENT_CLOSEOUT.md`](docs/07_ECS_DEPLOYMENT_CLOSEOUT.md)。

LEHUE-Manager 是实验运营与采集状态基础设施。**科研分析不搬云端。** 当前实现三条主线：

1. GPS acquisition：OwnTracks / Traccar → HTTP/HTTPS → FastAPI → participant authentication → SQLite + append-only JSONL → acquisition QC / CSV export。
2. Web Admin：PI/RA 登录 → 候选/被试/设备包/异常/账号管理 → GPS 与问卷状态汇入统一运营界面。
3. Participant Portal：每个被试一个 `/p/<token>` 专属工作入口 → 自动识别身份与 Study Day → 完成每日问卷并查看 GPS 回传状态。

公网根路径 `/` 是“光迹计划 / LEHUE”极简学术研究首页，介绍研究方向、参与者入口方式、清华大学建筑学院研究团队及主试联系方式。首页不提供被试编号查询或公共 Portal 登录，也不公开实验运营状态；参与者必须使用工作人员提供的专属二维码或链接。

## 当前结构

```text
LEHUE-Manager/
├── server/
│   ├── app/
│   │   ├── core/
│   │   │   ├── db.py               # 运营 + GPS + Questionnaire DB
│   │   │   ├── identity_db.py      # 身份/联系/账号 DB
│   │   │   └── web_security.py
│   │   ├── modules/
│   │   │   ├── study/              # 实验日程、教学与 Ready
│   │   │   ├── device/             # 设备分配、交接与归还
│   │   │   ├── acquisition_qc/     # 跨来源的每日核查与异常跟进
│   │   │   ├── gps/                # 协议适配、入库、归档补写、覆盖统计
│   │   │   ├── admin/              # Web Admin
│   │   │   ├── participant/        # 被试专属入口与任务编排
│   │   │   ├── questionnaire/      # 可独立调用的正式问卷定义与校验
│   │   │   └── light/              # Lighting 原件、解析和单文件核查
│   │   └── web/                    # Admin + Participant Portal 页面
│   ├── scripts/
│   ├── tests/
│   ├── test_seed/                   # Git 跟踪的纯模拟 TEST 初始数据
│   └── data/
│       ├── test/                    # TEST 运行数据，不提交 Git
│       └── prod/                    # PROD 正式数据，永不提交 Git
├── scripts/
├── docs/
├── docker-compose.yml
└── Caddyfile
```

## 当前能力

- 保留 v0.3.1 的 Web Admin、PI/RA 登录、非公开账号初始化、系统状态备份。
- 每个正式被试可在 Admin 中生成一个不可猜测的专属工作入口；重置入口后旧链接立即失效。
- Admin 配置卡与 Participant Portal 均可即时下载 iOS / Android 两份 OwnTracks `.otrc`；两份配置共用当前 participant GPS credential，不保存明文配置文件，凭据旋转后下载内容自动更新。Portal 按 S0 已知手机系统突出推荐版本，但始终保留两平台下载。
- GPS 密码和工作入口可在被试列表中随时查看、复制或重置；服务器保留 hash 认证并额外保存加密副本。
- 被试打开专属链接后无需填写姓名或被试号，服务器自动绑定 participant、研究日期与 Study Day。
- Participant Portal 参考原 ANOLighting 的移动端单卡片/任务列表结构，接入正式晨间/睡前问卷、Lighting 上传和 GPS 回传状态。
- Participant Portal 的帮助页提供精简 GPS 双平台设置教程与 Lighting 每日记录、佩戴、上传、充电和次日重启教程。
- 问卷不再依赖问卷星/每日 CSV 下载；答案直接写入 `lehue.sqlite3` 的 `questionnaire_responses`。
- 两份正式问卷由独立 `questionnaire/forms.py` 模块提供，均在一个移动端页面内完成，不建设复杂问卷设计器。
- Admin 的被试表与 Dashboard 可看到当前两个任务问卷的完成数。
- 问卷、Lighting、GPS 和 Daily QC 统一以实验日 `d` 归属：睡前问卷与次日起床后填写的晨间问卷都保存为 `date_local=d`，真实提交时间继续保存在 `submitted_at_utc`；`calendar_date_local` 仅记录实际提交日历日。
- Portal 显示当前任务和上一目标日缺失任务，更早缺项按明确实验日期列在折叠的“更早待补记录”中，不提供任意日期输入。只补填能够准确回忆的问卷；不确定时联系主试。`QUESTIONNAIRE_EVENING_CUTOFF_HOUR` 只决定睡前问卷默认目标日。Lighting 全天指向前一天；已明确打开的任务不会因跨午夜、补填或进入收尾阶段改变归属。
- 问卷保存成功后，即使页面状态刷新失败也不会要求重填。相同日期、相同问卷和相同规范化答案的重试返回原提交时间；不同内容仍拒绝覆盖。
- Lighting 每日统一按次晨流程：先将前一天原始数据保存到手机，再开启当天 20 小时 / 10 秒记录、断开蓝牙并佩戴，随后上传旧文件和填写晨间问卷。上传失败可稍后重试，不阻断新一天采集；睡前只填睡前问卷并按教学要求放置、充电。第 15 天只保存最后一份记录和完成问卷，不再启动新记录。
- Lighting 仍以 **7200 条**为完整采样基准，至少 **6480 条未饱和有效记录（90%）**才达到样本门槛；显示百分比的四舍五入不改变门槛。测试文件、明确日期/文件名归属冲突及明显短时记录不计入正式完成进度。PROD 的正式文件还需识别出足量带光谱的不同有效时刻。存量文件未自动重算，详见 [light-v5 说明](docs/09_ROBUSTNESS_AND_RECOVERY.md)。科研分析另做 Scientific QC。
- 同一被试的相同 Lighting raw 不得完成两个实验日；同日重试复用已有结果。已明确判为错日且记录起始日可核对的 raw 可在正确日重新提交，原错误记录保留且不计完成。正常跨午夜记录仍受支持。
- 同一候选只能绑定一个 participant ID，旧页面再次赋号会返回已绑定编号。结束曝光前仍可延期；结束曝光后普通编辑锁定实验日期，可编辑备注和负责人，不会恢复 GPS 或设备占用。
- 曝光结束后，最终晨间问卷在最终实验日次日开放，睡前问卷仍可补填。GPS 凭据在收尾期间接收实验期内缓存，结束时刻之后的新记录只确认收件而不入研究库，避免卡住手机上传队列；结题或重置凭据后旧凭据失效。
- 即使主试尚未点击结束曝光，超过计划结束日期后 Portal 也不再要求启动新 Lighting，最终任务固定在最后实验日；S2 和正式结题仍由主试结束曝光后开启。正常结题检查最终晨间、睡前、S2、合格的最终 Lighting，以及实验期内所有已发起但尚未完成的上传。无法补齐时填写原因强制结题，缺项保留在操作记录中。
- 准备测试的 GPS 须在本次准备后实际记录并及时回传（允许 1 分钟时钟差、最多 10 分钟传输延迟），单纯收到旧缓存不触发 Ready；已通过的测试不会因时间推移自动过期。Lighting 短测需至少两条含时间、未饱和光度值及原始光谱的有效记录，目标间隔 10 秒。PI 可在系统页下载逐小时光谱质控。详见 [S0、教学短测与光谱质控](docs/12_PILOT_QC.md)。
- 取消准备必须明确设备实际去向；已交付的设备进入待回收。确认收回后可整备为可用，或标记为“暂不可用”。设备编辑载入已有序列号。换机只登记已发生的交接，补录过去日期须填写实际时间，交接时间与登记时间分别保留。
- S0 来源 ID 在候选池可核对并提供已有来源候选值；同一人跨来源导入时整份拒绝，避免静默改归来源。人工纠正过的旧联系方式只保留在原始导入证据中，不再用作身份匹配别名。
- Daily QC 对同一个实验日直接核对 `evening[d] + morning[d] + lighting[d] + gps[d]`；前一实验日到 `QC_DAY_CLOSE_HOUR` 后才产生缺失提醒，补齐后下一次 QC 自动恢复。
- 若首日 GPS 唯一覆盖问题是启动晚于自然日边界，QC 单独提示主试核对实际启动时间，不生成被试补采提醒；仍不计为完整有效日。首日有效日口径尚待研究方案决定，本轮不改变 GPS 完整日标准或 Lighting 7200 / 6480 阈值。
- 为容纳晚睡晚起，前一暴露日默认到本地 18:00 才关闭并判缺；两条边界可分别通过 `QUESTIONNAIRE_EVENING_CUTOFF_HOUR` 和 `QC_DAY_CLOSE_HOUR` 调整。
- 旧数据库可原地升级：仅在首次给旧问卷表增加 `calendar_date_local` 列时迁移旧晨间日期并同步 Study Day。已有该列的数据库不再按“两个日期相等”猜测或自动移动记录；历史可疑记录须保留并人工核对。
- 系统状态备份自动包含问卷响应。

## 第一次 Windows 本地运行

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\scripts\windows_setup.ps1
.\scripts\windows_start.ps1
```

然后打开：

- Web Admin: `http://127.0.0.1:8085/admin`
- Health: `http://127.0.0.1:8085/health`
- API docs: `http://127.0.0.1:8085/docs`

在“被试 → 详情与处置 → 配置卡”中给被试生成“工作入口”，复制返回的专属链接后即可在手机/浏览器测试问卷和 GPS 状态。详见 `docs/04_PARTICIPANT_PORTAL_V0_4.md`。

## TEST / PROD 数据边界

- 每次启动必须显式选择 `test` 或 `prod`，运行期间不能从页面切换。
- `server/test_seed/` 是允许进入 Git 的纯模拟基线；新的或尚无记录的 TEST 环境会自动复制一次。
- TEST 后续操作只修改被 Git 忽略的 `data/test`，因此多地 `git pull` 不会产生 SQLite 冲突。
- PROD 只读写 `data/prod`，永远不会加载 `test_seed`；正式数据和 `.env` 始终被 Git 忽略。
- OSS 启动前须声明不同的 `OSS_BUCKET_TEST` / `OSS_BUCKET_PROD`，系统按环境选桶，不读取旧 `OSS_BUCKET`。启用备份时同样声明不同的 `BACKUP_OSS_BUCKET_TEST` / `BACKUP_OSS_BUCKET_PROD`。
- PROD 必须配置独立 `CREDENTIAL_ENCRYPTION_KEY_PROD` 和 `OSS_ROLE_NAME_PROD`；旧未分环境的密钥/AccessKey/角色配置只兼容 TEST。新建 PROD 用 `server_setup.sh prod` 生成独立密钥。已有 PROD 的原密钥必须原样迁到 `_PROD` 项，不能重新生成；若原密钥原本与 TEST 共用，须先通过停机 State Bundle 恢复为独立密钥。详见 [P0 升级说明](docs/08_PRE_FREEZE_P0.md)。

## 安全边界

- `.env`、TEST/PROD 运行库、raw JSONL、GPS、问卷响应和真实联系方式均不得提交 Git；唯一例外是明确标记为纯模拟的 `server/test_seed/`。
- `/p/<token>` 的 token 本身就是被试端身份凭据：服务器保存验证用的哈希及供授权主试查看的加密副本。持有链接的人可以代表被试访问工作入口，请勿转发或公开。
- 公网部署只暴露 Caddy 80/443；FastAPI 8000 不直接开放。
- 公开 `/health` 只返回最小健康状态 `{"status":"ok"}`；不公开数据数量、存储方式、运行环境、版本或最后接收时间等运营元数据。
- 当前仍是工程测试版本；正式被试前还需冻结登录/portal 限速策略，启用并验证定时异地备份，完成恢复演练及隐私流程。

## Lighting raw storage：本地与 OSS

Lighting 由 `light/storage.py` 管理。浏览器只获得 OSS 暂存对象的短时签名。服务器按实际字节和 SHA-256 校验，再把同一份内容写入独立的正式对象，解析结果保存到 `lighting_files`。日核查读取库中结果。重跑单文件核查时会重新读取、校验原件。

新对象键使用以下格式。历史键继续可读。查找文件请使用数据库或状态包中的 `object_key`，不要从 `upload_uid` 推导。

```text
raw/lighting/<participant_id>/<date_local>/pending_<random>.<ext>
raw/lighting/<participant_id>/<date_local>/light_<random>.<ext>
```

Windows 本地 TEST 默认不需要 OSS：

```powershell
$env:LEHUE_ENV = "test"
$env:LIGHT_STORAGE_BACKEND = "local"
```

此时 canonical raw 位于 `server/data/test/raw/lighting/...`。运行测试：

```powershell
server\.venv\Scripts\python.exe -m pytest server\tests -q
```

云端 TEST 或本地真实 OSS 集成测试使用独立的香港测试桶和最小权限凭据：

```powershell
$env:LEHUE_ENV = "test"
$env:LIGHT_STORAGE_BACKEND = "oss"
$env:OSS_BUCKET_TEST = "<TEST bucket>"
$env:OSS_BUCKET_PROD = "<独立 PROD bucket>"
$env:OSS_REGION = "cn-hongkong"
$env:OSS_CREDENTIAL_MODE = "access_key"
$env:OSS_ACCESS_KEY_ID = "<secret>"
$env:OSS_ACCESS_KEY_SECRET = "<secret>"
$env:RUN_OSS_INTEGRATION = "1"
server\.venv\Scripts\python.exe -m pytest server\tests\test_light_storage.py -q
```

`OSS_ENDPOINT` 可选，供 ECS 下载 QC 使用内网地址；浏览器直传使用 `OSS_PUBLIC_ENDPOINT`，不设置时由 `OSS_REGION` 生成公网地址。本地 AK/SK 仅用于显式 OSS 集成测试，不写入代码或 Git。

云端 TEST / PROD 设置 `OSS_CREDENTIAL_MODE=ecs_ram_role`，ECS 绑定 RAM Role 后无需配置 AK/SK；PROD 会拒绝 `access_key` 模式。Lighting 与自动备份共用同一个自动刷新临时凭据 provider。TEST 与 PROD 必须使用不同 bucket、RAM 权限和 SQLite 数据目录。

OSS 模式下 Participant Portal 先登记 `pending` 并取得约 15 分钟有效、只允许写入指定暂存对象的 PUT URL；浏览器直接上传 OSS，FastAPI 不接收 40 MB 文件。OSS 到件后记录变为 `uploaded`，ECS 下载并核对实际大小和 SHA-256，保存独立原件并执行单文件 QC，成功后状态为 `qc`。中断后重新选择同一文件会复用原 `upload_uid` 继续处理。本地 `test + local` 仍走原上传接口。

直传 bucket 需配置 CORS：允许 Participant Portal 的 HTTPS Origin、`PUT` 方法以及 `content-type`、`x-oss-meta-sha256` 请求头。不要使用 `*` Origin 承载正式实验。

## OwnTracks 冻结参数与 Acquisition QC

统一使用 OwnTracks **Move** 模式，目标采样间隔约 10 秒：Android 设置 Move 10 s；iOS 设置 `locatorInterval=10`、`locatorDisplacement=100`、`adapt=0`、`downgrade=0`。这是目标设置，不要求数据严格每 10 秒一个点；OS 后台调度、卫星定位条件、网络中断和恢复补传都会改变实际间隔。

Admin 点击“开始实验”后会直接显示 Onboarding Card，并即时生成基于该被试现有 credential 的 `.otrc` 文件和 `owntracks:///config` 链接；配置只在当前页面生成，不另存配置文件或版本。较新的 OwnTracks 默认禁用外部配置，需先在应用的高级/安全设置中允许 External Configuration，再打开链接或文件，并由用户确认导入。若手机不支持外部配置，卡片同时保留 HTTP URL、用户名和密码供手工填写。配置内容含 GPS 密码，只能交给对应被试，不要公开或转发。

高频 HTTP 鉴权仍使用随机 GPS credential 和数据库中的 PBKDF2 hash。进程只短时缓存已验证的“被试 + 当前 hash + 密码指纹”，默认 300 秒；重置凭据会改变数据库 hash，因此旧缓存立即失效。运行状态在近期收到旧记录时显示“补传中”。Daily GPS QC 只看点数、自然日首末覆盖和明显长断档，不计算轨迹距离或行为指标；阈值可用 `.env.example` 中的 `GPS_DAILY_*` 调整。

## 定时异地备份

`server/scripts/backup_to_oss.py` 生成与 Admin 下载、TEST 跨机迁移相同的 State Bundle：两个 SQLite 一致副本、GPS raw、manifest 和 credential 元数据。Lighting canonical raw 已在 OSS，只记录 bucket/object key/SHA256/size 引用，不重复复制。对象键自动包含 `test` 或 `prod`，两套运行环境使用不同 bucket 和对应 RAM 权限。

配置 `BACKUP_OSS_BUCKET_TEST` / `BACKUP_OSS_BUCKET_PROD`、`BACKUP_OSS_PREFIX` 后，备份脚本使用当前环境的 RAM Role credential provider，可先手工验证：

```bash
LEHUE_ENV=test docker compose exec -T api python scripts/backup_to_oss.py
```

再由服务器 cron 定期运行 `bash /opt/LEHUE-Manager/scripts/server_backup.sh`。备份桶必须私有，并定期做恢复演练。

在线恢复已禁用（API 返回 409，页面仅保留下载）。恢复使用 `bash scripts/server_snapshot.sh test restore filename.zip` 或 `prod restore filename.zip`：先停止 API 并检查已停止，保留 rollback 后替换状态，成功才重启；失败保持停止。

恢复前先验证待恢复包并验证凭据可解密。当前数据库正常时保留可恢复的 rollback ZIP；若当前库已损坏或当前密钥无法解密旧凭据，改为保留带 `RECOVERY_NOTE.txt` 的原始现场目录，再恢复有效备份。该目录不是 State Bundle，人工恢复仍需原密钥/配置。导出会拒绝密钥不匹配的数据库，避免产生无法恢复的备份；即使 Lighting 使用本地存储，备份桶也不能指向另一环境的 Lighting 桶。详细变更和验证见 [冻结前修复说明](docs/08_PRE_FREEZE_P0.md)。

## Admin GPS 轨迹诊断

“被试运行”列表只显示现有 GPS 在线状态、最后回传时间和“轨迹”按钮，不在列表加载时运行完整 GPS QC。轨迹 dialog 支持最近 1 h / 12 h / 24 h，数据只查询 `gps_locations`；endpoint 在一次按时间扫描中同时计算最新记录、总点数、最大间隔和低精度百分比，并完成显示降采样。超过 `QC_GAP_WARNING_SECONDS` 的时段不会用折线跨接。

Leaflet 1.9.4 已保存在 `server/app/web/vendor/leaflet-1.9.4/`，不依赖运行时 CDN。底图可以在 `.env` 中替换：

```env
GPS_TILE_URL=https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png
GPS_TILE_ATTRIBUTION=&copy; OpenStreetMap contributors
```

GPS raw JSONL 文件名按 `STUDY_TIMEZONE` 的自然日生成；JSONL 内部的 `server_received_at_utc` 等时间仍保持 UTC。
