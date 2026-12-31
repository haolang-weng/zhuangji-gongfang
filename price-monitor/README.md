# 装机工坊 · 每日价格监控

每天北京时间约 **03:30**（GitHub Actions cron `30 19 * * *`，UTC）自动核对一次京东商品页公开价格，只更新仓库里的小型价格数据文件，**不重建 5MB 的网页**，不需要本地电脑开机，也不需要额外的付费服务或 API Key。

## 数据源与口径

- **主数据源**：京东手机版公开商品页  
  `https://item.m.jd.com/product/<sku>.html`  
  页面内嵌的 `priceFloor.ext.jdPrice` 是商品公开展示价；采集器只读取这个价格，并用页面 `<title>` 做型号校验。
- **价格口径**：京东公开展示价，不含优惠券、PLUS 会员价、地区补贴、以旧换新；最终成交价以下单结算页为准。
- **不是实时行情**：每天一次（手动可随时触发）；网页顶部会显示最近核对时间、失败/暂无自动报价数量。
- **未使用的方案**：
  - `p.3.cn` 在 GitHub Actions 上实测连接超时，没有作为依赖。
  - [PriceCLI](https://github.com/int2t05/PriceCLI)（MIT）已调研：它默认的数据源是“公开促销聚合，属促销爆料而非实时库存”，不适合当京东每日商品价的主源，当前不依赖它。
  - 没有使用登录、Cookie、验证码识别、代理池或浏览器自动化绕过。遇到京东验证页会等待后低频重试有限次数，仍失败就保留上次有效价。
- **成本**：纯 Python 标准库、GitHub Actions（公开仓库免费额度）；首版**不调用任何大模型**，DeepSeek 成本为 0。03:30 本身也处于夜间低谷时段。

## 更新规则

1. **型号校验**：标题必须满足该 SKU 的校验词（品牌 + 型号等），否则 `failed`（`title_mismatch`），不改价。
2. **数值与区间校验**：不是正数、超出该品类安全区间、未找到价格 → `failed`，不改价。
3. **首次有效京东价**：用真实京东价替换内置 2026-12 参考价；内置价只是估算，可能和京东差距较大，所以首次不套用 30% 变动限制。之后才以实际京东价作为基准。
4. **0.5% 阈值**：已有京东价时，`|新价 - 旧价| / 旧价 > 0.005` 才改价（用“分”的整数运算，恰好 0.5% 不更新）；≤0.5% 只更新核对时间，不写 diff/history。
5. **30% 异常保护**：相对已发布京东价单日变动严格大于 30% → `pending_review`，保留旧价，只记录日志和报告；人工确认后再接受。
6. **失败保留旧价**：网络错误、京东验证页、页面无价格、型号不符都只更新该 SKU 的状态与日志，不覆盖已有价格；所有有效 SKU 互相独立。
7. **健康告警**：工作流把采集脚本退出状态作为告警依据。可抓取 SKU 的成功率低于 80% 时任务失败（GitHub 会把失败邮件发给仓库所有者）；单 SKU 失败不阻断其他 SKU。运行附件保存 30 天日志。

## 自动化流程

`.github/workflows/update-prices.yml`：

1. GitHub Actions 每天 `30 19 * * *` UTC（北京时间次日 03:30）运行，也支持手动 `workflow_dispatch`。
2. `price-monitor/collect.py` 顺序抓取映射好的 SKU（间隔 2.2 秒）；第一轮失败项等待 60 秒后第二轮冷却重试，单 SKU 每轮最多 4 次低频尝试。
3. `price-monitor/publish.py` 生成/合并：
   - `prices.json`：当前有效价、状态、来源、最近核对时间、失败/待复核/未映射计数。
   - `price-diff.json`：**只包含本次真实价格变化**。
   - `price-history/YYYY-MM.jsonl`：**只追加真实价格变化**（首次真实价与参考价不同也会记一条 `initial`）。
   - `price-report.json`：最近一次运行摘要和每个 SKU 的结果。
4. 工作流只 `git add` 价格数据文件；**不改 `index.html` 或任何页面代码**。无变化时不产生提交。
5. GitHub Pages 自动提供新的 `prices.json`；网页下次打开时读取。

## 网页如何动态展示

- `diy-pc-builder/src/prices.js` 在页面首次渲染前 `fetch('./prices.json')`，把有效价格覆盖到 `ZJData.PARTS`，兼容性、总价、预算和推荐都自动使用新价格。
- 顶部状态条：
  - 绿色：`每日参考价 · 核对 MM-DD HH:mm`
  - 黄色：超过 48 小时未核对、存在采集失败/待复核、或存在暂无自动报价的 SKU，并显示数量。
  - 灰色：`离线参考价 · 未联网更新`（`file://` 本地打开或价格文件不可用）。
- **离线回退**：双击单文件 HTML / 断网 / `prices.json` 读取失败时，继续使用 `src/data.js` 的内置参考价，不会出现空白或总价为 0。
- 首次接入后，日常改价无需再运行 `sh build.sh`，也不需要重新上传 HTML。

## 目录结构（仓库根 + 本地源码）

```text
仓库根（haolang-weng/zhuangji-gongfang）
├── index.html                         # 网页（首次接入动态价格时重建一次）
├── prices.json                        # 每日更新：当前有效价与元数据
├── price-diff.json                    # 每日更新：最近一次真实差异
├── price-report.json                  # 最近一次运行摘要 + 每 SKU 结果
├── price-history/YYYY-MM.jsonl        # 真实变动历史（最初为空）
├── price-monitor/
│   ├── catalog.json                   # 94 条核心目录 + 京东 SKU + 标题校验规则
│   ├── catalog-parts/*.json           # 各分类人工检索的 SKU 草稿/依据
│   ├── merge_catalog.py               # 合并草稿、生成校验规则（维护脚本）
│   ├── jd_mobile.py                   # 京东手机页抓取/解析/有限重试
│   ├── validate.py                    # 标题/数值/阈值/异常规则
│   ├── publish.py                     # 原子合并价格、diff、报告
│   ├── collect.py                     # 采集入口 + 两轮重试 + 日志
│   ├── tests/test_price_monitor.py    # 29 项 unittest
│   └── logs/                          # 运行日志（.gitignore，Actions 附件保留 30 天）
└── .github/workflows/update-prices.yml
```

本地网页工程的对应文件：

```text
diy-pc-builder/src/prices.js            # 运行时动态价格
diy-pc-builder/src/ui.js / index.template.html / style.css  # 状态条与文案
diy-pc-builder/test/live-price.mjs      # 真实浏览器：在线覆盖 + 失败回退
diy-pc-builder/test/cdp-run.mjs         # 原有端到端测试（离线回退）
diy-pc-builder/README.md                # 使用说明
```

## 当前覆盖

- 页面核心 6 类共 **94 条**：CPU 25、主板 20、内存 12、显卡 16、电源 10、机箱 11。
- 其中 **93 款实体配件**纳入抓价；`gpu-igpu`「使用 CPU 核显输出」是功能选项（¥0），不抓价。
- 截至 2027-01-01 第三次运行（`price-report.json`）：
  - **83 款已绑定**京东 SKU；本次尝试 83 款、成功 74 款（成功率 89.2%），**累计 79 款已取得真实京东价**。
  - **10 款未绑定**（无当前在售且精确匹配的商品页），继续使用内置参考价。
  - 4 款已绑定但本次仍处于失败/无公开价状态（`gpu-7600`、`gpu-7800xt`、`psu-tf750-sfx`、`case-s920`）；另有 `gpu-5070ti` 本次临时被风控拦截但保留上次有效价。
  - 4 款因相对已发布京东价单日变动超过 30% 被安全规则保留旧价待人工复核：`cpu-14600kf`、`cpu-9900x`、`cpu-9950x`、`mb-b650i-edge`（`price-report.json` 的 `pending_review` 状态）。
  - 这些数字会随每日运行变化，以仓库里的 `price-report.json` / `prices.json` 为准；历史变动只写入 `price-diff.json` / `price-history/`。

| 分类 | 实体配件（tracked） | 已绑定 SKU | 已取得真实京东价 |
|---|---:|---:|---:|
| CPU | 25 | 25 | 25 |
| 显卡 | 15 | 14 | 12 |
| 主板 | 20 | 16 | 16 |
| 内存 | 12 | 10 | 10 |
| 电源 | 10 | 8 | 7 |
| 机箱 | 11 | 10 | 9 |
| **合计** | **93** | **83** | **79** |

> 下表是无法找到当前在售精确页面的 10 款，**不拿近似型号硬凑**；它们仍显示内置参考价，页面顶部黄色状态会提示。

### 已知未绑定项（没有精确在售京东链接）

| 商品 | 原因 |
|---|---|
| `gpu-5090` | 中国行货为 RTX 5090 D，目标无 D 后缀版本未找到对应京东商品页 |
| `mb-b760m-a-d4` | 仅找到 MAG B760M-A WIFI DDR4 **II**，非目标非 II 版 |
| `mb-tuf-b550-plus` | 仅找到 M-ATX 的 B550M-PLUS WIFI II，目标为 ATX B550-PLUS WIFI II |
| `mb-z790-edge` | 仅找到 Z790 EDGE TI MAX / DDR4 / ITX，目标 DDR5 MPG Z790 EDGE WIFI 单板未见 |
| `mb-z890-a` | 仅找到带 S 后缀的 ROG STRIX Z890-A GAMING WIFI S |
| `ram-crucial-64-d5` | 仅找到非 Pro 普条或不同容量/频率的 Pro 套装 |
| `ram-trident-64-d5` | 仅找到同系列 C28，目标为 C30 |
| `psu-a550bn` | 历史单型号页已下架，当前仅见第三方多型号页 |
| `psu-a650gl` | 未检索到当前在售的京东单型号商品页 |
| `case-m2` | 现行在售为 M2 V2 / M2 Air / M2 MESH 等，初代 M2 未见 |

另有 4 个已绑定的旧链接在当前 GitHub Actions 网络下反复返回验证页/无价格占位，暂未取得过真实京东价：`gpu-7600`（旧 SKU `10079502883893`）、`gpu-7800xt`（`10084641433778`）、`psu-tf750-sfx`（`10078882358016`）、`case-s920`（`10057600335765`）。采集器每次都会尝试并在失败时记录原因；需要人工补充当前在售的精确替代 SKU。**所有缺口都如实显示在顶部状态条和 `price-report.json`，不会伪装成已更新。**

## 本地运行与验证

```sh
# 仅按内置参考价初始化 prices.json / price-diff.json / price-report.json
python3 price-monitor/collect.py --init-only

# 真实采集（需要能访问 item.m.jd.com；GitHub Actions 内已验证）
python3 price-monitor/collect.py \
  --delay 2.2 --timeout 30 --attempts 4 \
  --second-pass-cooldown 60 --second-pass-attempts 4

# 29 项单元测试
python3 -m unittest discover -s price-monitor/tests -v

# 网页：动态价格覆盖 + 失败回退（需要本机 Microsoft Edge）
cd diy-pc-builder
node test/live-price.mjs
node test/cdp-run.mjs
```

本地网络（本机 DNS）可能无法访问 `p.3.cn`，且 `item.m.jd.com` 可能触发验证；这不影响 GitHub Actions 的低频采集。不要为了抓取而提高频率或绕过验证页。

## 如何扩展/维护

1. 在 `price-monitor/catalog-parts/<category>.json` 更新某一款的京东 SKU、来源链接、标题与备注（找不到精确匹配就保持 `jd_sku: null`）。
2. 运行 `python3 price-monitor/merge_catalog.py`，检查生成的 `verify` 校验词是否准确（标题必须包含品牌和型号关键词）。
3. 运行单元测试；用 `python3 price-monitor/collect.py --no-write` 可只验证不写文件。
4. 提交后手动触发一次 GitHub Actions「每日价格更新」；查看 `price-report.json` 和日志附件。
5. 新增/下架商品、改规格仍按原流程修改 `diy-pc-builder/src/data.js` 并重建网页；**日常只有价格变化时不需要重建**。

### 人工处理 `pending_review`

某个 SKU 出现 `pending_review` 时，`prices.json` 中的旧价保持不变。确认京东页面价格是真实的长期改价后，可将该 SKU 在 `prices.json` 的 `price` 更新为确认后的新价、将 `status` 改为 `ok`（保留 `source: jd-mobile`），保存后下一轮会以此为新基准；不确认则一直保留旧价。

### 限制

- 京东页面改版、风控策略变化或商品下架会令部分 SKU 采集失败；失败时保留上一次有效价并记录原因。
- 价格是京东公开展示价，不是到手价；不同地区/会员/券后可能更便宜。
- 每日一次且只取公开页面，不监控库存、闪购、秒杀倒计时。
- 数据仅用于非商业学习项目；最终购买价格以下单页为准。
- 微信小程序当前仍使用本地内置参考价，未接入 `prices.json`。
