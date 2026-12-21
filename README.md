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
- `skills/worldcup-prediction`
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

1. 预测时按 skill 输出报告，报告末尾带有结构化的 `prediction-record`，由脚本保存到 `data/match-prediction/records/`
2. 比赛结束后记录实际比分，脚本计算方向命中、比分命中、对数损失等指标
3. 脚本生成复盘报告，标出样本量足够且偏差明显的分组（平局概率、热门球队信心、预期进球、置信度区分度等）
4. 诊断流程和修改规则见 `skills/match-score-prediction/references/evolution-playbook.md`：不足 10 场已开奖预测时不修改 skill，修改需要用户确认，每次修改都升版本并写入变更记录

命令行方式：

```bash
python skills/match-score-prediction/scripts/matchpred.py save --file <预测报告.md>
python skills/match-score-prediction/scripts/matchpred.py resolve <match_id> 2-1 --note "赛后备注"
python skills/match-score-prediction/scripts/matchpred.py report
python skills/match-score-prediction/scripts/matchpred.py pack
```

HTTP 接口见下面的示例 7 和示例 8。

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
│   ├── worldcup-prediction
│   │   └── SKILL.md
│   └── match-score-prediction
│       ├── SKILL.md
│       ├── references
│       │   ├── competitions.md
│       │   ├── lessons.md
│       │   └── evolution-playbook.md
│       └── scripts
│           └── matchpred.py
├── data
│   ├── travel
│   │   ├── destination-guide.md
│   │   └── shopping-guide.md
│   └── worldcup
│       └── reference-guide.md
└── skill_project
    ├── api
    │   ├── main.py
    │   ├── deep_agent_api.py
    │   ├── evolution_skill_api.py
    │   ├── langgraph_api.py
    │   └── schemas.py
    ├── evolution-skill
    │   ├── README.md
    │   └── service.py
    ├── evolution_skill_loader.py
    ├── services
    │   └── skill_service.py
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
- `GET /api/v1/evolution-skills`
- `POST /api/v1/evolution-skills/evolve`
- `POST /api/v1/langgraph-skill`
- `POST /api/v1/langgraph-sql-skill`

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
UV_CACHE_DIR=/tmp/uv-cache uv run python main.py run --scenario worldcup-prediction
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

### 7. 验证世界杯比分预测 skill

```bash
curl -X POST http://127.0.0.1:8000/api/v1/run-scenario \
  -H "Content-Type: application/json" \
  -d '{
    "scenario": "worldcup-prediction",
    "model": "gpt-4.1-mini"
  }'
```

或者使用自定义对阵：

```bash
curl -X POST http://127.0.0.1:8000/api/v1/validate-skill \
  -H "Content-Type: application/json" \
  -d '{
    "model": "glm-5-no-think-fast",
    "prompt": "请预测以下世界杯对阵的比分：巴西 vs 阿根廷、法国 vs 德国、英格兰 vs 西班牙。基于FIFA排名、历史战绩、球员状态进行分层概率分析，输出明确比分。"
  }'
```

### 7. 批量预测比分

一次传入 1 到 10 场对阵，返回每场的概率、比分和完整报告。模型调用是同步的，耗时可达到分钟级。

请求期间服务端控制台会输出每一步的进度：第几次调用模型、读取了哪些文件、最终报告的字数，以及每场比赛的记录是否保存成功。实测 4 场比赛约 40 秒，主要时间花在生成报告上。客户端的超时时间建议设置为 3 分钟以上。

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
- `status`：`saved` 新保存；`unchanged` 与已有预测相同；`locked` 该场已开奖，返回的是当时的预测；`conflict` 已有另一份未开奖的预测，返回的是已保存的那份；`missing` 模型没有为这场生成预测记录；`invalid` 模型给出的概率等字段不合规
- `report`：完整分析报告的保存路径；`data.report` 是模型输出的完整报告

同一场比赛重复调用不会覆盖已有预测。需要用新预测替换未开奖的旧预测时，在请求中传 `"force": true`。传 `"save": false` 时只返回预测，不保存记录。

### 8. 回填实际比分并评估预测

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

## 预期验证结果

### DeepAgents

- `validate-skill` 能直接执行自定义 prompt
- `run-scenario` 会读取服务端预置 prompt 再执行
- 旅游相关场景应命中 `travel-itinerary` 或 `travel-shopping`
- 世界杯比分预测场景应命中 `worldcup-prediction`

### LangGraph

- `langgraph-skill` 用于展示 skill routing 的基本骨架
- `langgraph-sql-skill` 会真实请求模型
- SQL 请求应按需加载对应 skill，而不是预先加载全部领域说明

### 比分预测接口

- `match-prediction/predict` 返回的每场比赛都带有 `prediction` 和 `match_id`
- 模型没有按格式输出时，对应比赛的 `status` 为 `missing` 或 `invalid`，并说明原因
- `match-prediction/results` 写入比分后返回得分，重复提交同一场不会覆盖已有结果

接口测试（模型调用使用替身，不访问网络）：

```bash
uv run python -m unittest skill_project/api/test_match_prediction_api.py
uv run python -m unittest skills/match-score-prediction/scripts/test_matchpred.py
```

### 自进化 skill

- `evolution-skills/evolve` 会基于当前 query 决定创建、更新或复用 skill
- 新生成的 skill 会落到 `generated_skills/evolution/skills`
- 后续构建 LangGraph registry 时，这些 evolved skill 会自动被加载

## 说明

- 这个项目的重点是“验证 skill 调用方式”，不是做完整生产功能
- `DeepAgents` 和 `LangGraph` 这两套实现是并行示例，便于横向比较
- 如果执行了 `uv sync`，`uv.lock` 可能变化
