# Code Video Studio

一个可配置工作流、大模型协作、审批驱动、代码渲染的动画生产系统。

当前版本已经实现：

- 逐步审批、关键节点审批和自动准备三种模式
- 需求、大纲、分镜、制作方案、动画 DSL、最终验收六阶段工作流
- 不可变产物版本与 SHA-256 绑定审批
- 上游变更导致下游审批失效
- 动画对象、动作、引用和时间轴静态校验
- 正式渲染前的最终授权门
- Pillow 确定性帧渲染与 FFmpeg H.264 视频编码
- 可选 Manim 高保真后端，同一 DSL 可生成 Manim 场景、动态视频对象、项目字体并编码 MP4
- 项目创建时固定渲染引擎，避免运行环境变化导致输出漂移
- 后台渲染任务、实时进度、失败恢复和版本化产物
- 页面内 MP4 播放器及下载入口
- SQLite 持久化和审计事件
- 可操作的 Web 控制台
- 知识讲解、社交短视频、产品演示三类项目流程模板
- 页面内可视化流程设计器，可增减可选阶段、调整顺序和设置审批门
- 自定义流程草稿/发布生命周期，项目创建时锁定所用流程版本
- 阶段级自然语言反馈、不可变版本历史和会话记录
- OpenAI-compatible 大模型 Provider 与确定性安全回退
- 模型 JSON 输出阶段契约、一次自动修复重试及 Provider/模型/Prompt 版本溯源
- 上游修改后下游产物自动标记过期，禁止误批旧版本
- 通用动画 DSL 到 Pillow/FFmpeg 的确定性编译器
- 每幕关键帧预览，可在正式授权前检查实际画面
- SQLite 持久化渲染队列与独立 Worker 进程
- 原子任务领取、Worker 心跳、取消、人工重试和自动重试上限
- 按场景时间轴生成 WebVTT 中文字幕并在播放器自动加载
- 可配置 OpenAI-compatible TTS，逐幕生成旁白并通过 FFmpeg 混合音视频
- 项目级素材库，支持图片、视频、音频和字体的安全上传
- 素材 SHA-256、来源、授权类型和署名记录
- DSL 图片对象通过 asset_id 引用，正式授权前强制执行版权检查
- 请求级 UUID、JSON 访问日志、存活/就绪探针与 Prometheus 指标
- 可选 Bearer Token 登录、viewer/editor/reviewer/owner 四级权限
- 项目、自定义流程、素材与渲染结果的组织级租户隔离
- 视频逐帧解码、音频对象定时混音和项目字体渲染
- 音视频 FFprobe 内容探测、字体结构校验和素材类型强校验
- OpenTelemetry 请求到队列 Worker 的跨进程 traceparent 传播
- 非 root 生产镜像、Web/Worker Compose 编排与 GitHub Actions CI

未配置模型时使用确定性生成器，保证项目仍可离线运行；配置模型后，阶段首次生成与对话修订会使用结构化 JSON 输出。正式渲染不再绑定具体主题，而是消费已校验的动画 DSL。项目可以固定使用 Code Canvas 快速确定性后端或 Manim 高保真后端，二者共用审批、队列、字幕、旁白、动态视频、项目字体和播放器协议。Manim 子进程采用文件日志避免管道死锁，并由 `CVS_MANIM_TIMEOUT_SECONDS` 设置硬超时。

## 启动

```bash
make install
make dev
```

需要 Manim 高保真后端时安装可选依赖（macOS 还需 Cairo/Pango 与 pkg-config）：

```bash
brew install pkg-config cairo pango
.venv/bin/pip install -e '.[manim]'
```

另开一个终端启动独立渲染 Worker：

```bash
make worker
```

Web 进程只负责将正式渲染请求写入持久化队列，Worker 可以独立重启。页面顶部会显示 Worker 在线状态。

部署平台可使用 `/health/live` 作为存活探针、`/health/ready` 作为就绪探针；Prometheus 可抓取 `/metrics`。所有 HTTP 响应带 `X-Request-ID`，访问日志使用相同 ID 关联排障。

配置 `CVS_OTEL_ENDPOINT` 后，HTTP 请求 span 会把 W3C `traceparent` 写入持久化渲染任务，独立 Worker 继续同一条 trace。可用 `CVS_OTEL_SAMPLE_RATIO` 控制采样比例。

容器化启动：

```bash
docker compose up --build
```

镜像以非 root 用户运行，Web 和 Worker 共享持久卷并由健康检查协调启动。GitHub Actions 会运行测试、依赖漏洞审计和生产镜像构建。

本地未配置 `CVS_DATABASE_URL` 时继续使用 SQLite；生产 Compose 默认启动 PostgreSQL 17，并让 Web 与 Worker 共用 `CVS_DATABASE_URL`。PostgreSQL 队列领取使用事务级 advisory lock 与 `FOR UPDATE SKIP LOCKED`，确保多 Worker 下并发配额和任务领取保持原子性。

打开 <http://127.0.0.1:8000>。

## 接入大模型

复制 `.env.example` 中的三个 `CVS_LLM_*` 变量到运行环境。系统兼容提供 `/chat/completions` 的 OpenAI-compatible 服务：

```bash
export CVS_LLM_BASE_URL="https://api.openai.com/v1"
export CVS_LLM_API_KEY="your-key"
export CVS_LLM_MODEL="your-model"
make dev
```

密钥只从环境变量读取，不写入项目数据库或产物。页面顶部会明确显示当前是 AI 模式还是本地确定性模式。

## 组织权限

默认 `CVS_AUTH_MODE=disabled`，以本地 owner 身份运行。生产环境推荐设为 `oidc`，配置 `CVS_OIDC_ISSUER`、`CVS_OIDC_AUDIENCE` 和 `CVS_OIDC_JWKS_URL`；系统校验 JWT 签发方、受众、签名、有效期，并从可配置声明读取组织和角色。无法接入身份平台时也可使用 `token` 模式，通过 `CVS_AUTH_TOKENS` 配置长随机令牌、用户、组织和角色。页面会建立仅用于图片、字幕和视频加载的 HttpOnly 严格同站会话；业务写接口仍要求 Bearer Header，降低跨站请求风险。

角色权限依次为：viewer 只读、editor 制作与修改、reviewer 额外拥有审批和正式渲染授权、owner 额外拥有流程模板发布和组织管理。Owner 可在页面顶部“组织管理”创建邮箱绑定邀请、查看成员目录，并创建或撤销有期限的服务令牌。邀请令牌和服务令牌明文只返回一次，数据库仅保存 SHA-256 哈希；所有创建、接受和撤销动作都写入审计事件。跨组织项目、流程模板、成员和媒体访问均被隔离。

### 接入旁白

语音服务可以复用大模型的 URL 和密钥，也可以单独配置：

```bash
export CVS_TTS_BASE_URL="https://api.openai.com/v1"
export CVS_TTS_API_KEY="your-key"
export CVS_TTS_MODEL="your-tts-model"
export CVS_TTS_VOICE="alloy"
```

未配置 TTS 时渲染仍会完成，并输出 MP4 与逐幕对齐的 WebVTT 字幕；配置后会额外生成旁白音轨并混入 MP4。

## 项目素材库

进入项目后展开“项目素材库”，上传文件并登记自有、商业授权、公有领域、CC0 或 CC BY 等授权信息。系统会校验扩展名、MIME 类型、图片内容、大小，并保存 SHA-256。

动画 DSL 中的图片对象必须使用项目内的 `asset_id`：

```json
{"id":"hero","type":"image","asset_id":"素材 UUID","region":"center"}
```

来源不明的素材可以先保存为 `unknown`，但在补全授权信息前不能通过正式渲染授权。

## 自定义制作流程

在创建项目区域展开“设计自定义流程”，可以从内置或已发布流程复制，调整阶段名称、说明、顺序和审批门。草稿不会出现在项目流程选择器中；发布后，新项目使用最新版本，已经创建的项目继续锁定原版本，避免生产过程被模板升级意外改变。

## 图形动画与曲线

AI 动画规格生成会接收上游分镜，将视觉描述编译为实际对象；纯文字场景会触发一次修复，仍不合格则拒绝保存。文字只用于标题、标签和公式，不应承载绘图指令。本地无模型模式提供通用图形占位，不能代替针对主题的动画设计。

Pillow 后端支持归一化 `box: [x, y, width, height]` 定位；多条曲线使用相同 box 可以叠加。`function_plot` 支持 `sin/cos/linear/square/fourier`，用 `keyframes` 插值振幅、频率、相位与谐波项数，用 `reveal` 从左向右描线。例如：

```json
{
  "id": "sum", "type": "function_plot", "function": "fourier",
  "box": [0.1, 0.32, 0.8, 0.4], "terms": 1, "color": "#FFFFFF",
  "keyframes": [{"at": 0, "terms": 1}, {"at": 8, "terms": 8}],
  "reveal": {"at": 0, "duration": 2}
}
```

`terms` 是奇次谐波的项数，例如 4 对应 1、3、5、7 次谐波；合成波按 `4/π` 归一化逼近振幅为 1 的方波。非整数项数将下一谐波逐渐加入，形成连续变化。`box/keyframes/reveal` 当前仅用于 Pillow；Manim 支持静态曲线与自身时间轴动作。

## 测试

```bash
make test
```

## 目录

```text
app/
  domain.py       领域模型与状态枚举
  repository.py   SQLite 版本与审计存储
  services.py     工作流、审批和生成服务
  workflows.py    可配置项目流程模板
  model_provider.py  大模型 Provider 与安全回退
  stage_contracts.py 模型阶段输出契约与修复校验
  compiler.py     动画 DSL 确定性帧编译器
  manim_backend.py 动画 DSL 到 Manim 场景的高保真编译与执行
  speech.py       TTS Provider 与旁白生成
  assets.py       素材上传、校验与授权记录
  dsl.py          动画 DSL 白名单与校验器
  main.py         FastAPI 接口
  static/         Web 控制台
tests/            工作流测试
```

## 下一步

1. 接入实际生产身份平台、S3 桶、LLM 与 TTS 服务，并执行容量、故障恢复和安全渗透验收。
2. 根据实际流量目标配置多 Worker 扩缩容、数据库备份策略和告警接收渠道。

生产告警规则、Prometheus 抓取配置与 Grafana 仪表盘模板位于 `deploy/observability/`。

数据库结构由版本账本管理。应用启动会幂等升级；部署流水线也可在发布前显式执行 `python -m app.migrations upgrade`，或用 `python -m app.migrations status` 检查版本。Compose 环境可运行 `docker compose --profile tools run --rm migrate`。

素材、预览、字幕和成片支持本地或 S3 兼容对象存储。设置 `CVS_STORAGE_BACKEND=s3`、`CVS_S3_BUCKET`、`CVS_S3_REGION`，使用 MinIO 时再设置 `CVS_S3_ENDPOINT`。Web 与 Worker 使用标准 `AWS_ACCESS_KEY_ID`、`AWS_SECRET_ACCESS_KEY` 或实例角色认证；对象保持私有，由应用鉴权后读取，不需要开放桶权限。

生产迁移、PostgreSQL 备份、恢复演练、对象存储权限、扩缩容和发布门禁见 `deploy/OPERATIONS.md`。运行 `docker compose --profile tools run --rm backup` 可生成时间戳化的 PostgreSQL custom-format 备份；恢复操作刻意保持人工确认，避免误覆盖生产数据。
