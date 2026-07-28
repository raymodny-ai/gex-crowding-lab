<img src="https://r2cdn.perplexity.ai/pplx-full-logo-primary-dark%402x.png" style="height:64px;margin-right:32px"/>

# GEX翻负信号 × 情绪拥挤度模型：量化策略开发方案

这套策略的核心逻辑是双层过滤:用 Gamma Exposure(GEX)翻负捕捉"做市商结构性放大波动"的市场机制层面信号,再叠加 NAAIM/AAII/PCR 拥挤度分数判断"当前情绪是否已到极端",两者共振时才触发交易,单独出现则降权观望。

## 核心信号逻辑

GEX 翻负意味着做市商从"逢高卖逢低买"的正Gamma抑制波动模式,转为"追涨杀跌"的负Gamma放大波动模式,历史上常伴随剧烈趋势性行情或加速下跌 。但GEX翻负本身只反映"市场机制",不反映"情绪极端程度"——真正的高胜率交易窗口出现在GEX翻负与情绪拥挤度指标同时达到极值的时刻,因为此时市场既有放大波动的结构条件，又有情绪反转的动能基础 。[^1][^2][^3][^4]


| 市场状态 | GEX 状态 | 拥挤度分数 | 策略含义 |
| :-- | :-- | :-- | :-- |
| 情绪顶+机制放大 | 翻负(<0) | 高位(>80,看多拥挤) | 顶部反转做空/买入看跌价差高胜率窗口 [^3][^5] |
| 情绪底+机制放大 | 翻负(<0) | 低位(<20,看空拥挤) | 底部急跌反弹做多窗口 [^1] |
| 单纯负Gamma无情绪极端 | 翻负(<0) | 中性(20-80) | 仅提示波动率抬升,不做方向性下注，降仓位或用跨式策略博弈波动 [^3] |
| 正Gamma环境 | 正值(>0) | 任意 | 做市商压制波动,适合均值回归/卖权策略(iron condor) [^4][^2] |

## 数据层：接入方案

GEX数据本身不像NAAIM/AAII/PCR那样有免费官方历史下载渠道,需要通过第三方API或自行用期权持仓量计算获取。

- 商业API方案：Quant Data、SpotGamma、FlashAlpha 均提供按行权价的Gamma敞口REST接口,Quant Data 的 `/v1/options/tool/exposure-by-strike` 端点可直接返回SPY/SPX等6000+标的的逐行权价Call/Put Gamma数据,适合Python直接对接[^6][^7]
- 自建计算方案：若不想付费订阅,可用CBOE或OPRA的期权链数据(含未平仓量、Gamma、行权价),按 `GEX = Gamma × OpenInterest × 100 × SpotPrice^2 × 0.01` 公式自行加总逐行权价的Call GEX与Put GEX,再计算Net GEX和Zero Gamma Flip点位[^5][^8]
- 情绪数据层：复用已验证的NAAIM/AAII/PCR拉取与合成模块(见上一轮已构建的crowding_score.py逻辑)


## 项目工程结构

已生成完整的项目骨架文件,采用模块化分层设计,便于后续扩展多品种、多策略。

## 开发路线图(4个阶段)

**阶段一：数据管道搭建(1-2周)。** 优先跑通GEX获取(建议先用免费的自算方案验证逻辑,再评估是否升级付费API),同时把已有的NAAIM/AAII/PCR模块产品化为定时任务，确保每日/每周自动更新落库 。[^7]

**阶段二：信号融合与回测(2-3周)。** 定义Gamma Flip的精确判定规则(如"Net GEX连续N日为负"而非单日噪音),构建二维信号矩阵(GEX状态 × 拥挤度分数分位),用vectorbt或backtrader在SPX/SPY历史数据上做事件驱动回测,重点验证共振信号相对单一信号的超额胜率与夏普比率提升 。[^9][^4]

**阶段三：风险管理与仓位模型(1-2周)。** 负Gamma环境下市场波动会显著放大，需要用波动率目标(vol-targeting)动态调整仓位规模，而非固定仓位；同时设定硬止损，因为负Gamma环境中趋势可能非线性加速 。[^10][^3]

**阶段四：实盘/模拟盘部署与监控(持续)。** 接入IBKR/Alpaca等经纪商API做自动化下单，搭建每日信号报告(HTML/邮件推送)，展示当前GEX状态、拥挤度分数、Call Wall/Put Wall关键价位，人工复核后再决定是否启动自动化执行 。[^11][^5]

## 关键风险提示

负Gamma环境本身伴随更高的尾部风险和更剧烈的滑点，加上情绪拥挤度指标存在滞后性(NAAIM/AAII为周频)，二者结合时需要用日频/盘中的GEX数据做"确认层"，避免完全依赖低频情绪数据做择时决策，建议先用至少3-5年历史数据做样本外回测再考虑实盘部署 。[^4][^10]
<span style="display:none">[^12][^13][^14][^15]</span>

<div align="center">⁂</div>

[^1]: https://www.reddit.com/r/options_trading/comments/1s4sod1/why_todays_selloff_accelerated_a_gex_and_dealer/

[^2]: https://support.spotgamma.com/hc/en-us/articles/15214161607827-GEX-Gamma-Exposure-Explained-What-It-Is-and-How-SpotGamma-Uses-It

[^3]: https://fattail.ai/gamma-exposure-gex-explained/

[^4]: https://menthorq.com/guide/year-end-gamma-pinning-dynamics/

[^5]: https://www.futunn.com/learn/detail-gamma-exposure-gex-understand-market-maker-behavior-and-grasp-market-trends-91343-260479011

[^6]: https://flashalpha.com/articles/best-gex-api-2026-flashalpha-vs-spotgamma-vs-unusual-whales

[^7]: https://help.quantdata.us/en/articles/15807345-gamma-exposure-gex-api-python-quickstart-dealer-positioning-guide

[^8]: https://spotgamma.com/gamma-exposure-gex/

[^9]: https://flashalpha.com/articles/gex-trading-system-playbook-negative-gamma-flip-rules

[^10]: http://www.moomoo.com/hans/community/feed/stop-guessing-whether-prices-will-rise-or-fall-four-real-116635665563657

[^11]: https://www.insiderfinance.io/gamma-exposure/API

[^12]: https://optioncharts.io/options/STRF/gamma-exposure

[^13]: https://spotgamma.com/

[^14]: https://www.youtube.com/watch?v=YDbSbkLfi20

[^15]: https://www.reddit.com/r/options/comments/1nsqpm0/gamma_exposure_dealer_positioning/

