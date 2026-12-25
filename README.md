# Skill Calling Verification

这个项目是一个最小验证仓库，目标不是做完整业务，而是验证两种不同的 `skill` 调用方式：

1. `DeepAgents` 风格：由主代理根据用户任务直接命中本地 skill
2. `LangChain / LangGraph` 官方风格：通过 on-demand skills 按需加载领域技能，而不是在一开始把全部上下文塞进 system prompt

项目里保留了两套示例，方便对比：

- `DeepAgents` 示例偏向“本地 skill 自动命中”
- `LangGraph` 示例偏向“官方 skill middleware + load_skill 工具 + 按需加载”

## 项目目标

这个仓库主要回答三个问题：

1. 本地 skill 能不能被正确识别和调用
2. 同一个项目里能不能同时验证不同 skill 框架的调用方式
3. 如何用 CLI 和 FastAPI 快速跑一遍验证

## 两种 skill 调用方式

### 1. DeepAgents 方式

这一套实现放在 `skill_project/services/skill_service.py` 和 `skills/` 目录。

核心特点：

- 使用 `create_deep_agent(...)`
- 主代理直接挂载本地 `skills=["/skills"]`
- 根据 prompt 内容自动命中对应 skill
- 支持一个请求里触发单 skill 或双 skill 场景

当前示例 skill：

- `skills/travel-itinerary`
- `skills/travel-shopping`
- `skills/skill-creator`
- `skills/match-score-prediction`

当前验证接口：

- `POST /api/v1/validate-skill`
- `POST /api/v1/run-scenario`

适合验证的问题：

- 给一段 prompt，代理是否会命中本地 skill
- 固定场景下，不同模型是否会稳定走到同一个 skill
- 一个请求里是否能连续处理两个交付物

### 2. LangChain / LangGraph 官方格式

这一套实现放在 `skill_project/langgraph_skill/` 和 `skill_project/api/langgraph_api.py`。

核心特点：

- 使用 `create_agent(...)`
- 通过 `SkillMiddleware` 暴露轻量 skill 简介
- 通过 `load_skill` 工具按需加载 skill 完整内容
- skill 不会在请求开始时全部注入上下文，而是由 agent 在需要时再加载

当前示例包括两类：

- 旅游 skill demo：`POST /api/v1/langgraph-skill`
- SQL assistant on-demand skills demo：`POST /api/v1/langgraph-sql-skill`

其中 SQL assistant 示例更接近官方教程的思路：

- 先暴露可用 skill 列表
- 再由模型决定是否调用 `load_skill`
- 按需加载 `sales_analytics` 或 `inventory_management`

适合验证的问题：

- agent 是否会在需要时调用 `load_skill`
- loaded skill 是否能进入当前 agent state
- 不同领域 skill 是否能被动态切换

### 3. 自进化 skill

这一套实现放在 `skill_project/evolution-skill/`、`skill_project/evolution_skill_loader.py` 和 `skill_project/api/evolution_skill_api.py`。

核心特点：

- 基于用户当前 query 自动抽取可复用的 skill 信号
- 与 `generated_skills/evolution/skills` 里的已有 skill 做匹配
- 未命中时创建新 skill
- 命中但出现新范围、新示例或新触发词时更新已有 skill
- 最终以本地 JSON 形式持久化，后续会自动并入 LangGraph skill registry

调用方式：

- `GET /api/v1/evolution-skills`：查看当前所有自进化生成的 skill
- `POST /api/v1/evolution-skills/evolve`：输入一条 query，触发一次 skill 演化

自进化流程：

1. 接收用户 query，并做规范化。
2. 让模型提取技能名、描述、触发词、标签、适用场景等结构化信号。
3. 读取本地已进化 skill 列表，判断当前 query 是“复用已有 skill”“更新已有 skill”还是“创建新 skill”。
4. 如果需要创建或更新，则生成最终的 `SKILL.md` 风格内容，并写入 `generated_skills/evolution/skills/*.json`。
5. 后续 LangGraph registry 构建时，会自动把这些 evolved skill 加载进来参与匹配。

适合验证的问题：

- 系统能不能把零散 query 逐步沉淀成稳定 skill
- 一个 skill 是否能随着后续 query 持续扩展
- 新生成的 skill 是否能自动进入后续 skill 路由链路

### 4. 比分预测自进化 skill

`skills/match-score-prediction` 是一个不限赛事的足球比分预测 skill，带有“预测 → 开奖打分 → 诊断偏差 → 修订 skill”的闭环：

1. 预测时按 skill 输出报告，报告末尾带有结构化的 `prediction-record`，由脚本保存到 `data/match-prediction/records/`。模型给出的是两队的预期进球；胜平负概率、比分概率和总进球区间由 `matchpred.py derive` 按泊松分布计算，保存记录时一律按预期进球重新计算
2. 比赛结束后记录实际比分，脚本计算方向命中、比分命中、对数损失等指标
3. 脚本生成复盘报告，列出方向命中和各范围比分的命中率（与模型给出的概率对比），标出样本量足够且偏差明显的分组（平局概率、热门球队信心、预期进球、置信度区分度等），并按 skill 版本、比分计算方式和预测模型分组统计；预测记录的 `model` 字段是实际生成该预测的模型，用接口预测时由服务端写入，用命令行保存时取报告开头的 `<!-- model: ... -->`
4. 诊断流程和修改规则见 `skills/match-score-prediction/references/evolution-playbook.md`：已开奖预测每满 4 场复盘一次，不足 4 场时不修改 skill，修改需要用户确认，每次修改都升版本并写入变更记录

命令行方式：

```bash
python skills/match-score-prediction/scripts/matchpred.py derive 1.6 1.2
python skills/match-score-prediction/scripts/matchpred.py save --file <预测报告.md>
python skills/match-score-prediction/scripts/matchpred.py resolve <match_id> 2-1 --note "赛后备注"
python skills/match-score-prediction/scripts/matchpred.py report
python skills/match-score-prediction/scripts/matchpred.py pack
```

HTTP 接口见下面的示例 8 和示例 9。

### 5. 红楼梦景区行程编排

`skill_project/hongloumeng_schedule/` 是一个独立于 skill 验证的示例模块，为廊坊红楼梦景区编排游览行程：

- 剧目与场次管理，按客流预测排队时间
- 记录用户身份和观演偏好
- 结合排队时间、步行距离和偏好，生成个性化的行程顺序

接口前缀为 `/hongloumeng`，说明见 `skill_project/hongloumeng_schedule/README.md`。

## 项目结构图

```text
skill-project
├── main.py
├── skills
│   ├── travel-itinerary
│   │   └── SKILL.md
│   ├── travel-shopping
│   │   └── SKILL.md
│   ├── skill-creator
│   │   └── SKILL.md
│   └── match-score-prediction
│       ├── SKILL.md
│       ├── CHANGELOG.md
│       ├── template.md
│       ├── references
│       │   ├── competitions.md
│       │   ├── lessons.md
│       │   └── evolution-playbook.md
│       └── scripts
│           ├── matchpred.py
│           └── test_matchpred.py
├── data
│   ├── travel
│   │   ├── destination-guide.md
│   │   └── shopping-guide.md
│   └── match-prediction
│       ├── records
│       └── reports
├── generated_skills
│   └── evolution
│       └── skills
└── skill_project
    ├── api
    │   ├── main.py
    │   ├── deep_agent_api.py
    │   ├── evolution_skill_api.py
    │   ├── langgraph_api.py
    │   ├── match_prediction_api.py
    │   ├── schemas.py
    │   ├── test_match_evolution_api.py
    │   └── test_match_prediction_api.py
    ├── evolution-skill
    │   ├── README.md
    │   └── service.py
    ├── evolution_skill_loader.py
    ├── hongloumeng_schedule
    │   ├── api.py
    │   ├── README.md
    │   └── ...
    ├── services
    │   ├── skill_service.py
    │   ├── match_prediction_service.py
    │   └── match_evolution_service.py
    ├── llm
    │   └── openai_client.py
    └── langgraph_skill
        ├── agent.py
        ├── middleware.py
        ├── tools.py
        ├── registry.py
        ├── graph.py
        ├── service.py
        ├── state.py
        └── example_skills
            └── travel_itinerary.py
```

## 调用关系图

### DeepAgents 路径

```text
Client / CLI
    ↓
deep_agent_api.py / main.py
    ↓
skill_service.py
    ↓
create_deep_agent(...)
    ↓
本地 skills 目录
    ├── travel-itinerary
    ├── travel-shopping
    └── skill-creator
```

### LangGraph 官方风格路径

```text
Client
    ↓
langgraph_api.py
    ↓
langgraph_skill/service.py
    ↓
create_agent(...)
    ↓
SkillMiddleware
    ↓
load_skill tool
    ↓
按需加载 skill content
```

### 自进化 skill 路径

```text
Client
    ↓
evolution_skill_api.py
    ↓
evolution_skill_loader.py
    ↓
evolution-skill/service.py
    ↓
提取 query 信号 / 匹配已有 skill / 创建或更新 skill
    ↓
generated_skills/evolution/skills/*.json
    ↓
langgraph_skill/registry.py 按启动或调用时加载
```

## 安装依赖

```bash
UV_CACHE_DIR=/tmp/uv-cache uv sync
```

## 配置模型

默认读取 `config/local.toml`。

先编辑配置：

```bash
vim config/local.toml
```

填写模型参数：

```toml
[llm]
default_model = "gpt-4.1-mini"
openai_api_key = "your_key"
openai_base_url = ""
```

如果要切换环境，可以设置：

```bash
export APP_ENV=dev
```

支持的环境：

- `dev`
- `test`
- `local`
- `prod`

### 配置联网 agent（可选）

批量预测比分时，默认先由字节联网 agent 检索每场比赛的赛前数据（排名积分、伤停、近 5 场、交锋、赛程等，以及所属联赛本赛季的胜平负比例和场均进球，附数据日期和来源网址），模型再依据这些数据按 skill 分析。不配置时模型只依据已掌握的信息预测，并把无法核实的数据写进记录的 `missing_data`。

在 `config/local.toml` 中填写（`config/*.toml` 设置了 skip-worktree，本地修改不会进入提交）：

```toml
[web_agent]
bot_id = "你的 bot_id"
api_key = "你的密钥"
```

也可以改用环境变量 `WEB_AGENT_API_KEY`，它的优先级高于配置文件，适合容器和 CI。`base_url` 和 `service_name` 的默认值分别是 `https://open.feedcoopapi.com/agent_api/agent/chat/completion` 和 `ask_echo`，需要时在 `[web_agent]` 中覆盖。

## 如何运行验证

### 方式一：启动 FastAPI

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run uvicorn skill_project.api.main:app --reload
```

或者：

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run python -m skill_project
```

启动后可访问这些接口：

- `GET /health`
- `GET /api/v1/skills`
- `GET /api/v1/scenarios`
- `POST /api/v1/validate-skill`
- `POST /api/v1/run-scenario`
- `POST /api/v1/match-prediction/predict`
- `POST /api/v1/match-prediction/results`
- `POST /api/v1/match-prediction/evolve`
- `GET /api/v1/evolution-skills`
- `POST /api/v1/evolution-skills/evolve`
- `POST /api/v1/langgraph-skill`
- `POST /api/v1/langgraph-sql-skill`
- `/hongloumeng/*`：红楼梦景区行程编排接口

### 方式二：使用 CLI 跑 DeepAgents 场景

查看本地 skills：

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run python main.py list-skills
```

运行预置场景：

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run python main.py run --scenario itinerary
```

也可以运行其他场景：

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run python main.py run --scenario shopping
UV_CACHE_DIR=/tmp/uv-cache uv run python main.py run --scenario dual-skills
UV_CACHE_DIR=/tmp/uv-cache uv run python main.py run --scenario skill-creator
UV_CACHE_DIR=/tmp/uv-cache uv run python main.py run --scenario match-prediction
```

覆盖默认 prompt：

```bash
UV_CACHE_DIR=/tmp/uv-cache uv run python main.py run \
  --scenario itinerary \
  --prompt "请读取 data/travel/destination-guide.md，为亲子家庭写一份北海涠洲岛四日轻松行程"
```

## FastAPI 验证示例

### 1. 验证 DeepAgents 自定义 prompt

```bash
curl -X POST http://127.0.0.1:8000/api/v1/validate-skill \
  -H "Content-Type: application/json" \
  -d '{
    "model": "gpt-4.1-mini",
    "prompt": "请读取 data/travel/destination-guide.md，为情侣设计一份北海涠洲岛四天三晚行程"
  }'
```

### 2. 验证 DeepAgents 预置场景

```bash
curl -X POST http://127.0.0.1:8000/api/v1/run-scenario \
  -H "Content-Type: application/json" \
  -d '{
    "scenario": "dual-skills",
    "model": "gpt-4.1-mini"
  }'
```

### 3. 验证 LangGraph 旅游 skill demo

```bash
curl -X POST http://127.0.0.1:8000/api/v1/langgraph-skill \
  -H "Content-Type: application/json" \
  -d '{
    "user_request": "帮我规划一个四天三晚的海岛旅行，并顺便推荐防晒和伴手礼"
  }'
```

### 4. 验证 LangGraph SQL on-demand skills

```bash
curl -X POST http://127.0.0.1:8000/api/v1/langgraph-sql-skill \
  -H "Content-Type: application/json" \
  -d '{
    "model": "gpt-4.1-mini",
    "user_request": "帮我写一个按月统计销售额趋势的 SQL"
  }'
```

### 5. 触发一次自进化 skill

```bash
curl -X POST http://127.0.0.1:8000/api/v1/evolution-skills/evolve \
  -H "Content-Type: application/json" \
  -d '{
    "query": "帮我整理一个适合亲子家庭的海岛四天三晚行程生成规则"
  }'
```

### 6. 查看当前已进化 skill 列表

```bash
curl http://127.0.0.1:8000/api/v1/evolution-skills
```

### 7. 验证足球比分预测 skill

这个场景用的是假设的对阵，只验证代理能否命中 `match-score-prediction` skill，不会保存预测记录。

```bash
curl -X POST http://127.0.0.1:8000/api/v1/run-scenario \
  -H "Content-Type: application/json" \
  -d '{
    "scenario": "match-prediction",
    "model": "gpt-4.1-mini"
  }'
```

或者使用自定义对阵：

```bash
curl -X POST http://127.0.0.1:8000/api/v1/validate-skill \
  -H "Content-Type: application/json" \
  -d '{
    "model": "glm-5-no-think-fast",
    "prompt": "请使用 match-score-prediction skill 预测以下对阵的比分：巴西 vs 阿根廷、法国 vs 德国、英格兰 vs 西班牙。逐场给出胜平负概率、比分概率和明确比分。"
  }'
```

### 8. 批量预测比分

一次传入 1 到 10 场对阵，返回每场的概率、比分和完整报告。模型调用是同步的，耗时可达到分钟级。

请求期间服务端控制台会输出每一步的进度：联网检索到几项数据、第几次调用模型、读取了哪些文件、最终报告的字数，以及每场比赛的记录是否保存成功。不联网时实测 4 场比赛约 40 秒，主要时间花在生成报告上。开启联网检索后实测 2 场比赛约 70 秒，其中联网检索约 16 秒；每场比赛会向联网 agent 发出 1 到 2 次请求（漏项补查一次）。客户端的超时时间建议设置为 3 分钟以上。

```bash
curl -X POST http://127.0.0.1:8000/api/v1/match-prediction/predict \
  -H "Content-Type: application/json" \
  -d '{
    "matches": [
      {"home": "阿森纳", "away": "切尔西", "competition": "英超", "stage": "第17轮", "kickoff": "2026-12-27"},
      {"home": "利物浦", "away": "曼城"},
      {"home": "皇家马德里", "away": "巴塞罗那"},
      {"home": "拜仁慕尼黑", "away": "多特蒙德"}
    ]
  }'
```

`competition`、`stage`、`kickoff` 可以不传，由模型查证后填写。`data.predictions` 中每场比赛对应一个元素：

- `prediction`：最可能的方向、胜平负概率、按概率排序的比分、预期进球、总进球区间、置信度、关键风险
- `match_id`：回填实际比分时使用
- `status`：`saved` 新保存；`unchanged` 与已有预测相同；`locked` 该场已开奖，返回的是当时的预测；`conflict` 已有另一份未开奖的预测，返回的是已保存的那份；`missing` 模型没有为这场生成预测记录；`invalid` 模型给出的记录不合规，例如缺少两队的预期进球
- `report`：完整分析报告的保存路径；`data.report` 是模型输出的完整报告
- `web_research`：这场比赛的联网检索情况。`status` 为 `ok` 时，`found` 是查到的项目数，`missing` 是没查到的项目名；`failed` 表示检索出错，`reason` 给出原因；`started` 表示比赛已经开球，这时不检索，避免赛后的信息被当成本场预测的依据

在请求中传 `"web_research": false` 可以关闭联网检索，只依据模型已掌握的信息预测。检索出错或比赛已开球时，这场比赛照常预测，不受影响。

同一场比赛重复调用不会覆盖已有预测。需要用新预测替换未开奖的旧预测时，在请求中传 `"force": true`。传 `"save": false` 时只返回预测，不保存记录。

### 9. 回填实际比分并评估预测

```bash
curl -X POST http://127.0.0.1:8000/api/v1/match-prediction/results \
  -H "Content-Type: application/json" \
  -d '{
    "results": [
      {"match_id": "20261227-阿森纳-vs-切尔西", "score": "2-1", "note": "主队控制了比赛"},
      {"match_id": "20261227-利物浦-vs-曼城", "score": "1-1"}
    ]
  }'
```

`data.results` 返回每场的预测比分、实际比分和得分；`data.summary` 返回全部已开奖预测的方向命中率、对数损失及其对照值；`data.report` 是复盘报告，样本量足够时会列出偏差信号。已记录过的结果不会被覆盖，需要更正时传 `"force": true`。

### 复盘并改进预测 skill

`POST /api/v1/match-prediction/evolve` 从已开奖预测与实际结果的偏差中诊断问题，由模型提出对 `match-score-prediction` 的修改，吸取此前预测踩过的坑。诊断过程对应 `skills/match-score-prediction/references/evolution-playbook.md` 的第 3 到 7 步。

```bash
# 只诊断：返回证据包、诊断和修改建议，不改动任何文件
curl -X POST http://127.0.0.1:8000/api/v1/match-prediction/evolve \
  -H "Content-Type: application/json" -d '{}'

# 诊断后直接写入 skill
curl -X POST http://127.0.0.1:8000/api/v1/match-prediction/evolve \
  -H "Content-Type: application/json" -d '{"apply": true}'

# 写入确认过的修改：把诊断结果里的 changes 原样或修改后传回，这一步不再调用模型
curl -X POST http://127.0.0.1:8000/api/v1/match-prediction/evolve \
  -H "Content-Type: application/json" \
  -d '{"apply": true, "changes": [{"kind": "lesson_add", "title": "经验的标题", "status": "生效", "evidence": "S4：平均预期总进球 2.5，实际 4.4（n=8）", "rule": "预测时具体要做什么", "scope": "全部赛事", "expected_effect": "总进球误差"}]}'
```

请求字段：

- `apply`：默认 `false`，只返回诊断和修改建议；`true` 时写入 skill
- `changes`：确认后的修改，最多 2 处。省略时由模型诊断生成；传入时 `apply` 必须为 `true`
- `min_n`：判定偏差信号和触发复盘所需的已开奖场次，默认 4
- `model`：诊断时使用的模型，省略时用默认模型

`data` 中的字段：

- `signals`、`pack`：偏差信号和诊断证据包（复盘报告、各信号的案例表、全部已开奖案例）
- `diagnosis`、`conclusion`：模型对每个偏差信号的判断和一句话结论
- `changes`：每处修改的内容和校验结果，`status` 为 `valid` 或 `invalid`，没有通过校验的原因写在 `message` 中
- `applied`、`version`、`previous_version`、`changelog`：是否已写入、写入前后的 skill 版本和写入变更记录的条目
- `message`：这次处理结果的说明

修改的类型：

| `kind` | 作用 | 版本号 |
|---|---|---|
| `lesson_add` | 在 `references/lessons.md` 新增一条经验 | 末位加 1 |
| `lesson_revise` | 整条替换已有的经验，可用于改为“复核中”或“已撤销” | 末位加 1 |
| `competition_add` | 在 `references/competitions.md` 新增一个赛事条目 | 末位加 1 |
| `text_edit` | 精确替换 `SKILL.md`、`template.md` 或 `references/competitions.md` 中的一段文字 | 中间位加 1 |

写入时会同时更新 `SKILL.md` 的版本号和 `CHANGELOG.md`。任何一处修改没有通过校验，整个请求都不会写入文件。下面的情况不会修改 skill：

- 已开奖场次少于 `min_n`，或者没有检测到偏差信号：不调用模型
- 距上次通过本接口写入时，新增的已开奖场次少于 `min_n`：按“每满 4 场复盘一次”的规则拒绝写入，只查看诊断建议不受影响
- `text_edit` 的原文在文件中找不到、出现多次，或者要改版本号

每次诊断调用一次模型，耗时可达到分钟级。

## 预期验证结果

### DeepAgents

- `validate-skill` 能直接执行自定义 prompt
- `run-scenario` 会读取服务端预置 prompt 再执行
- 旅游相关场景应命中 `travel-itinerary` 或 `travel-shopping`
- 比分预测场景应命中 `match-score-prediction`

### LangGraph

- `langgraph-skill` 用于展示 skill routing 的基本骨架
- `langgraph-sql-skill` 会真实请求模型
- SQL 请求应按需加载对应 skill，而不是预先加载全部领域说明

### 比分预测接口

- `match-prediction/predict` 返回的每场比赛都带有 `prediction` 和 `match_id`
- 模型没有按格式输出时，对应比赛的 `status` 为 `missing` 或 `invalid`，并说明原因
- `match-prediction/results` 写入比分后返回得分，重复提交同一场不会覆盖已有结果
- 配置了联网 agent 时，预测请求中每场比赛的 `web_research.status` 为 `ok`，报告中列出了用到的来源网址；没查到的项目写在预测记录的 `missing_data` 中
- `match-prediction/evolve` 默认只返回诊断和修改建议，skill 文件保持不变；`apply` 为 `true` 时才写入，并同时升级版本号和更新变更记录
- 已开奖场次不足、没有偏差信号，或距上次写入新增的场次不足时，`match-prediction/evolve` 不修改 skill，原因写在 `message` 中

接口测试（模型调用和联网检索都使用替身，不访问网络）：

```bash
uv run python -m unittest skill_project/api/test_match_prediction_api.py
uv run python -m unittest skill_project/api/test_match_evolution_api.py
uv run python -m unittest skill_project/services/test_web_agent.py
uv run python -m unittest skill_project/core/test_config.py
uv run python -m unittest skills/match-score-prediction/scripts/test_matchpred.py
```

### 自进化 skill

- `evolution-skills/evolve` 会基于当前 query 决定创建、更新或复用 skill
- 新生成的 skill 会落到 `generated_skills/evolution/skills`
- 后续构建 LangGraph registry 时，这些 evolved skill 会自动被加载

## 说明

- 这个项目的重点是“验证 skill 调用方式”，不是做完整生产功能
- `DeepAgents` 和 `LangGraph` 这两套实现是并行示例，便于横向比较
- 比分预测只维护 `match-score-prediction` 一个 skill，不再按赛事单独建 skill；赛事差异写在它的 `references/competitions.md` 中
- 早期按赛事编写的预测 skill、世界杯自进化脚本及其文档已从仓库移除，需要时从 git 历史查看（提交 `4f66279`、`7af9a6a`、`46210cd`）
- 如果执行了 `uv sync`，`uv.lock` 可能变化
