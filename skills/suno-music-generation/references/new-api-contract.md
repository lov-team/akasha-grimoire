# new-api Suno 事实合同

事实源：`new-api` 当前实现（2026-12-07 Kie jobs 接口迁移后）的路由、DTO、Suno adaptor 与测试。部署可能改变可用渠道和上游模型，调用前以目标环境模型列表为准。

## 客户端入口

| 动作 | 方法与路径 | new-api 路由模型 |
| --- | --- | --- |
| 生成歌曲 | `POST /suno/submit/MUSIC` | `suno_music` |
| 查询任务 | `GET /suno/fetch/{public_task_id}` | 不重新选渠道 |

认证使用 `Authorization: Bearer <new-api token>`。

提交响应是对象。旧版 Suno 原生路由成功时为 `{"code":"success","data":"<public_task_id>"}`；当前任务控制器在任务持久化后统一返回 `{"id":"<public_task_id>","task_id":"<public_task_id>","status":"queued",...}`。客户端应从两种成功 envelope 取公开 task id。查询响应成功时 `code` 为 `success` 且 `data` 是任务对象，核心字段为：

- `status`：`SUBMITTED`、`QUEUED`、`IN_PROGRESS`、`SUCCESS` 或 `FAILURE`；
- `fail_reason`：失败原因；
- `data`：成功时为歌曲数组；
- 每首歌曲可含 `audio_url`、`image_url`、`video_url`、`title`、`text` 与 `metadata.duration`。

## 提交字段

| 字段 | 用途 |
| --- | --- |
| `gpt_description_prompt` | 自然语言歌曲描述 |
| `prompt` | 自定义歌词 |
| `title` | 自定义歌词模式标题 |
| `tags` | 风格、流派、人声等标签 |
| `mv` | 上游音乐模型：`V6`（默认）、`V6_MINI`、`V6_WILD` |
| `negative_tags` | 排除的风格或特征 |
| `duration`、`vocal_gender`、`variety`、`style_weight`、`weirdness_constraint` | 仅自定义歌词模式 |
| `image_urls`、`audio_urls`、`video_urls` | 仅描述模式的参考素材，公开 HTTP(S) URL |
| `make_instrumental` | 是否生成纯音乐 |

描述与自定义歌词应二选一。当前 Kie adaptor 会把 title/tags 视为 custom mode 信号，因此脚本要求自定义歌词同时提供标题和风格，描述模式则不附加 title/tags。

## 模型兼容基线

2026-12-07 复核 Kie [`Generate Music`](https://docs.kie.ai/suno-api/generate-music)：Suno 已迁到 Kie jobs 接口（`POST /api/v1/jobs/createTask`，`model=ai-music-api/generate`，查询 `GET /api/v1/jobs/recordInfo`），V6 之前的模型全部标为停用。new-api 的 Kie 适配器把 `mv` 映射为 jobs 接口的 `input.model`，旧请求传入的 `V3_5` 到 `V5_5` 统一按 `V6` 提交。客户端入口 `/suno/submit/MUSIC` 与 `/suno/fetch/{id}` 不变。部署差异仍以目标环境的渠道模型和实时错误为准，不应无限重试 400。

## 余额不足充值

官方 new-api 的提交与轮询鉴权请求走共享契约 [`../../../shared/recharge-contract.md`](../../../shared/recharge-contract.md)。已成功提交后若轮询余额不足，只重试该 fetch，不重新 submit。结果媒体下载使用公开 HTTP(S) URL，不走充值路径。

## 等待与安全

- Suno 是异步任务，不能把提交 2xx 当成歌曲生成完成。
- 本地脚本内部轮询即可；不要让主 Agent 高频读取任务。
- 只下载 `http`/`https` 结果，拒绝 `file:` 等协议。
- 结果 URL 可能带签名 query；日志只记录文件名、字节数和 task id，不记录完整 URL。
- 不在 Skill 中硬编码 new-api 地址、token、渠道 id 或生产配置。
