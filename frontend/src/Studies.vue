<script setup>
import Trials from "./Trials.vue";
import { marked } from "./marks.js";
import { computed, ref } from "vue";
const props = defineProps({ labs: Object, page: Number, now: Number });
const selected = ref("");
const review = computed(() => props.labs?.competition);
const day = computed(
  () =>
    review.value?.history?.find((r) => r.day === selected.value) ||
    review.value?.history?.[0],
);
const money = (n) =>
  n == null
    ? "—"
    : (n < 0 ? "−" : "") +
      "$" +
      Math.abs(n).toLocaleString("en-US", {
        minimumFractionDigits: 2,
        maximumFractionDigits: 2,
      });
const pct = (n) => (n == null ? "—" : (100 * n).toFixed(2) + "%");
const stamp = (n) =>
  n
    ? new Date((n + 28800) * 1000).toISOString().slice(5, 19).replace("T", " ")
    : "尚未更新";
</script>
<template>
  <section class="panel study" v-if="page === 2">
    <div class="head">
      <h2>公允价值与已实现波动率</h2>
      <small>{{ stamp(labs.fair?.asOf) }}</small>
    </div>
    <p class="sub">
      用 Binance 现货 90
      分钟收益估算涨跌概率，参考价与合约结算源有偏差。每分钟前 25
      秒评估，扣费后估计差额至少 $0.08 才复核。5 / 15 分钟独立模拟。
    </p>
    <template v-if="labs.fair">
      <p class="warning" v-if="labs.fair.error || now - labs.fair.at > 40">
        模型数据等待更新 {{ labs.fair.error }}
      </p>
      <p class="sub" v-if="Object.keys(labs.fair.errors || {}).length">
        <span v-for="(s, c) in labs.fair.errors" :key="c"
          >{{ c }} · {{ s }}　</span
        >
      </p>
      <div class="grid" v-if="labs.fair.rows?.length">
        <table>
          <thead>
            <tr>
              <th>场次</th>
              <th>开场估值 / 最近收盘</th>
              <th>已实现 / 加权年化波动</th>
              <th>模型涨概率</th>
              <th>方向 / 含费成本</th>
              <th>每份估计差额</th>
              <th>状态</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="r in labs.fair.rows" :key="r.coin + r.minutes">
              <td>{{ r.coin }} · {{ r.minutes }} 分钟</td>
              <td>
                {{ +r.reference.toPrecision(6) }} / {{ +r.spot.toPrecision(6) }}
              </td>
              <td>{{ pct(r.rv) }} / {{ pct(r.ewma) }}</td>
              <td>{{ pct(r.p) }}</td>
              <td>{{ r.side }} {{ money(r.ask) }}</td>
              <td>{{ money(r.edge) }}</td>
              <td>{{ now - r.at > 25 ? "快照已过期" : r.status }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p class="sub" v-else>等待已完成的分钟数据和场次目录。</p>
    </template>
  </section>
  <section class="panel study" v-if="page === 1">
    <div class="head">
      <h2>全市场组合逻辑</h2>
      <small>{{ stamp(labs.logic?.at) }}</small>
    </div>
    <p class="sub">
      逐页扫描开放事件，比较同源价格阶梯和互斥组合。每腿 5 份，扣费后每组至少剩
      $0.02 并复核新报价。按各腿实际结果结算。
    </p>
    <template v-if="labs.logic">
      <p class="warning" v-if="labs.logic.error || now - labs.logic.at > 90">
        目录或盘口待更新 {{ labs.logic.error }}
      </p>
      <p class="sub">
        已完成 {{ labs.logic.rounds }} 轮 · 本轮 {{ labs.logic.events }} 个事件
        / {{ labs.logic.markets }} 个合约 · 无可验证组合
        {{ labs.logic.skipped }} 个事件 · 规则匹配 {{ labs.logic.groups }} 组 ·
        报价不足 {{ labs.logic.unpriced }} 批
      </p>
      <p class="sub">
        有效比较 {{ labs.logic.checked }} 次 · 初筛达标
        {{ labs.logic.qualified }} 次 · 累计模拟成交 {{ labs.logic.n }} 笔 ·
        已结算 {{ money(labs.logic.pnl) }}
      </p>
      <div class="grid" v-if="labs.logic.rows?.length">
        <table>
          <thead>
            <tr>
              <th>本轮历史快照</th>
              <th>组合</th>
              <th>示例合约</th>
              <th>每组成本</th>
              <th>规则最低支付</th>
              <th>扣费后差额</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="(r, i) in labs.logic.rows" :key="i">
              <td>{{ stamp(r.at) }}</td>
              <td>{{ r.name }}</td>
              <td>{{ r.title }}</td>
              <td>{{ money(r.cost) }}</td>
              <td>{{ money(r.floor) }}</td>
              <td>{{ money(r.edge) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </template>
  </section>
  <section class="panel study" v-if="page === 1">
    <div class="head">
      <h2>跨周期配对 · 5 / 15 分钟</h2>
      <small>{{ stamp(labs.horizon?.at) }}</small>
    </div>
    <p class="sub">
      每刻钟的最后 5 分钟比较 7
      个币种。低基准买涨，高基准买跌。两边含费总成本不超过 $0.98 才复核。
    </p>
    <template v-if="labs.horizon">
      <p
        class="warning"
        v-if="labs.horizon.error || now - labs.horizon.at > 15"
      >
        行情待更新 {{ labs.horizon.error }}
      </p>
      <p class="sub">
        {{
          labs.horizon.window
            ? "同到期窗口内 · 基准价与规则匹配 " +
              (labs.horizon.matched ?? 0) +
              "/7 · 有效报价 " +
              (labs.horizon.rows?.length ?? 0)
            : "下次窗口 " + stamp(labs.horizon.nextWindow)
        }}
        · 本次启动检查 {{ labs.horizon.checks }} 次 · 达标
        {{ labs.horizon.qualified }} 次 · 累计成交 {{ labs.horizon.n }} 笔 ·
        已结算 {{ money(labs.horizon.pnl) }}
      </p>
      <div
        class="grid"
        v-if="
          !labs.horizon.error &&
          now - labs.horizon.at <= 12 &&
          labs.horizon.rows?.length
        "
      >
        <table>
          <thead>
            <tr>
              <th>配对</th>
              <th>低 / 高基准价</th>
              <th>每组成本</th>
              <th>最低支付减成本</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="r in labs.horizon.rows" :key="r.title">
              <td>{{ r.title }}</td>
              <td>
                {{ r.strikes.map((v) => Number(v.toPrecision(7))).join(" / ") }}
              </td>
              <td>{{ r.cost.toFixed(4) }}</td>
              <td>{{ r.edge.toFixed(4) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p class="sub" v-else-if="labs.horizon.window">
        等待基准价和同步的可成交报价。
      </p>
    </template>
    <p v-else class="sub">等待首次扫描</p>
  </section>
  <section class="panel study" v-if="page === 1">
    <div class="head">
      <h2>实时双边套利 · 独立模拟</h2>
      <small>北京时间 {{ stamp(labs.pair?.at) }}</small>
    </div>
    <template v-if="labs.pair">
      <p class="sub">
        热门订阅 {{ labs.pair.total }} 个 · 本次有效
        {{ now - labs.pair.at > 12 ? 0 : labs.pair.fresh }} 个 · 本次启动后检查
        {{ labs.pair.checks }} 次 · 已合并 {{ labs.pair.closed }} 笔 · 净收益
        {{ money(labs.pair.pnl) }}
      </p>
      <p
        v-if="labs.pair.error || now - labs.pair.at > 12 || !labs.pair.fresh"
        class="warning"
      >
        {{ labs.pair.error || "等待有效双边报价" }} · 暂停本轮撮合
      </p>
      <div v-else class="grid">
        <table>
          <thead>
            <tr>
              <th>市场</th>
              <th>每组含费成本</th>
              <th>每组净差</th>
              <th>份数</th>
              <th>快照延迟</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="(r, i) in labs.pair.rows" :key="i">
              <td>{{ r.title }}</td>
              <td>{{ r.cost.toFixed(4) }}</td>
              <td>{{ r.edge.toFixed(4) }}</td>
              <td>{{ r.qty }}</td>
              <td>{{ r.lag }} 秒</td>
            </tr>
          </tbody>
        </table>
      </div>
    </template>
    <p class="sub">
      订阅热门市场，每档最多使用 10%
      深度。双边报价需连续两次通过核验，成本含手续费与缓冲。按两侧同时成交估算，未覆盖单边成交风险。
    </p>
  </section>
  <section v-if="page === 2" class="panel study">
    <div class="head">
      <h2>机场最高温 · 气象模型</h2>
      <small>{{ stamp(labs.weather?.at) }}</small>
    </div>
    <p class="sub">
      根据合约指定的机场，比较 GFS、ICON、ECMWF 的逐小时预报。按扣费后优势
      4%、8%、12% 三档独立模拟，以下为 8% 对照组，全部结果见模拟账本。
    </p>
    <p class="warning" v-if="labs.weather?.error || labs.history?.error">
      数据源重试中 ·
      {{ labs.weather?.error || labs.history?.error }}，请核对更新时间
    </p>
    <template v-if="labs.weather">
      <p class="sub">
        本批覆盖 {{ labs.weather.covered }} / {{ labs.weather.total }} 个 ·
        已结算 {{ labs.weather.closed }} 笔 · 观察净收益
        {{ money(labs.weather.pnl) }}
      </p>
      <div class="grid">
        <table>
          <thead>
            <tr>
              <th>最高温合约</th>
              <th>气象站</th>
              <th>预报批次 UTC</th>
              <th>模型数</th>
              <th>符合概率</th>
              <th>观察方向</th>
              <th>扣费后差值</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="r in labs.weather.rows" :key="r.title">
              <td>{{ r.title }}</td>
              <td>{{ r.station }}</td>
              <td>{{ r.run }}</td>
              <td>{{ r.n }}</td>
              <td>{{ pct(r.p) }}</td>
              <td>{{ r.side || "—" }}</td>
              <td>{{ pct(r.edge) }}</td>
            </tr>
          </tbody>
        </table>
      </div></template
    >
    <h3>历史预报回测</h3>
    <p v-if="labs.history?.n" class="sub">
      {{ stamp(labs.history.at) }} · {{ labs.history.n }} 个独立站日 · 气象误差
      {{ labs.history.brier }} · 市场误差
      {{ labs.history.market }}。比较同一批合约的 Brier
      分数，越低越好。没有历史盘口时不推算利润。
    </p>
    <p class="sub" v-else>等待匹配历史预报、截止前价格和最终结算。</p>
    <small
      >数据来自
      <a href="https://open-meteo.com/" target="_blank" rel="noopener"
        >Open-Meteo</a
      >
      和 Aviation Weather Center。模型概率未经充分校准。</small
    >
  </section>
  <section class="panel study" v-if="page === 3">
    <div class="head">
      <h2>高手钱包榜 · 模拟跟单</h2>
      <small>{{ stamp(labs.leaders?.at) }}</small>
    </div>
    <p class="sub">
      公开月榜前 100 名，每人最多核对最近 500
      条已平仓记录。按事件合并，按剔除最大单次盈利后的净额排序，合格者优先。历史表现不能保证跟单收益。
    </p>
    <p
      v-if="
        labs.leaders?.error ||
        labs.copy?.error ||
        !labs.copy?.fresh ||
        now - labs.leaders?.at >= 2700 ||
        now - labs.copy?.at > 180
      "
      class="warning"
    >
      等待最新钱包记录 {{ labs.leaders?.error || labs.copy?.error || "" }} ·
      不追补过期信号
    </p>
    <p class="sub" v-if="labs.ranking">
      本轮已核对 {{ labs.ranking.checked }} / {{ labs.ranking.target }} 个钱包 ·
      失败 {{ labs.ranking.failedCount }} 个
    </p>
    <template v-if="labs.leaders?.rows">
      <p class="sub">
        入选 {{ labs.leaders.qualified }} / {{ labs.leaders.rows.length }} ·
        本轮共识 {{ labs.copy?.signals ?? "—" }} · 累计跟单
        {{ labs.copy?.n ?? "—" }} 笔 · 已结算 {{ labs.copy?.closed ?? "—" }} 笔
        · 净收益 {{ money(labs.copy?.pnl) }}
      </p>
      <div class="grid" style="max-height: 520px">
        <table>
          <thead>
            <tr>
              <th>钱包</th>
              <th>事件 / 天数</th>
              <th>盈利占比</th>
              <th>总盈利 / 总亏损</th>
              <th>已实现</th>
              <th>剔除最大盈利</th>
              <th>筛选</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="(r, i) in labs.leaders.rows" :key="r.address">
              <td :title="r.address">{{ i + 1 }}. {{ r.name }}</td>
              <td>{{ r.events }} / {{ r.days }}</td>
              <td>{{ pct(r.hit) }}</td>
              <td>{{ r.pf?.toFixed(2) ?? "—" }}</td>
              <td>{{ money(r.net) }}</td>
              <td>{{ money(r.robust) }}</td>
              <td>{{ r.why }}</td>
            </tr>
          </tbody>
        </table>
      </div></template
    >
    <p class="sub">
      只观察入榜后发生、最近 3
      分钟内至少两个合格钱包的同向买单，按跟单时的盘口和费用独立模拟。未通过筛选时保持空仓。
    </p>
  </section>
  <section class="panel study" v-if="page === 1">
    <div class="head">
      <h2>自动做市与跨市场套利 · 独立模拟</h2>
      <small>{{ stamp(labs.maker?.at) }}</small>
    </div>
    <div class="grid">
      <table>
        <thead>
          <tr>
            <th>策略</th>
            <th>待结算</th>
            <th>已结算</th>
            <th>已结算净收益</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="[k, label] in [
              ['maker', 'Bands 双向做市'],
              ['adaptive', '自适应做市'],
              ['exclusive', '互斥合约套利'],
              ['spread', '跨平台价差'],
            ]"
            :key="k"
          >
            <td>{{ label }}</td>
            <td>{{ labs[k]?.n != null ? labs[k].n - labs[k].closed : "—" }}</td>
            <td>{{ labs[k]?.closed ?? "—" }}</td>
            <td>{{ money(labs[k]?.pnl) }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <p class="sub">
      有效挂单 {{ now - labs.maker?.at <= 12 ? labs.maker?.bids : 0 }} 个 ·
      仅在卖单穿过模拟挂价后记成交，单边库存可能亏损。互斥合约本轮可比
      {{ labs.exclusive?.comparisons ?? 0 }} 对，最佳扣费差额
      {{ money(labs.exclusive?.best) }}。
    </p>
    <h3>自适应做市 · 与 Bands 同步观察</h3>
    <p class="warning" v-if="labs.adaptive?.error">{{ labs.adaptive.error }}</p>
    <p class="sub" v-if="labs.adaptive">
      {{ stamp(labs.adaptive.at) }} ·
      {{
        labs.adaptive.paused
          ? "已停止挂单"
          : now - labs.adaptive.at > 12
            ? "行情待更新"
            : "观察中"
      }}
      · 有效挂单 {{ now - labs.adaptive.at <= 12 ? labs.adaptive.bids : 0 }} 个
      · 本次启动撤换
      {{ labs.adaptive.cancels ?? 0 }}
      次。按中间价波动、买卖深度和持仓调整报价，同事件限一笔未平仓。
    </p>
    <div
      class="grid"
      v-if="labs.adaptive?.rows?.length && now - labs.adaptive.at <= 12"
    >
      <table>
        <thead>
          <tr>
            <th>合约</th>
            <th>方向</th>
            <th>买价</th>
            <th>距中间价目标</th>
            <th>同价排队量</th>
            <th>深度失衡</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="r in labs.adaptive.rows.filter((r) => now - r.placed <= 6)"
            :key="r.token"
          >
            <td>{{ r.title }}</td>
            <td>{{ r.side }}</td>
            <td>{{ r.price }}</td>
            <td>{{ money(r.margin) }}</td>
            <td>{{ r.queue }}</td>
            <td>{{ pct(r.imbalance) }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <h3>Polymarket × Kalshi · 7 币种 / 15 分钟</h3>
    <p class="sub">
      {{ stamp(labs.spread?.at) }} ·
      两地结算价格源不同，可能同时亏损。每组价差达到 $0.05
      后复核，双方确认结算后计入收益。
    </p>
    <p class="sub" v-if="labs.spread?.coverage && now - labs.spread.at < 40">
      <span v-for="(status, coin) in labs.spread.coverage" :key="coin"
        >{{ coin }} · {{ status }}　</span
      >
    </p>
    <p
      class="warning"
      v-if="
        labs.spread?.error || labs.venueClose?.error || labs.settlements?.error
      "
    >
      {{
        labs.spread?.error || labs.venueClose?.error || labs.settlements?.error
      }}
      · 等待重试
    </p>
    <div
      v-if="labs.spread?.rows?.length && now - labs.spread.at < 40"
      class="grid"
    >
      <table>
        <thead>
          <tr>
            <th>币种 / 截止时间</th>
            <th>Polymarket</th>
            <th>Kalshi</th>
            <th>扣费后每组价差</th>
            <th>双亏损失 / 5 组</th>
            <th>采样时间</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="r in labs.spread.rows.filter((r) => now - r.at < 40)"
            :key="r.coin"
          >
            <td>{{ r.coin }} · {{ stamp(r.end) }}</td>
            <td>{{ r.side === "no" ? "Up" : "Down" }} {{ money(r.poly) }}</td>
            <td>{{ r.source }} · {{ r.side }} {{ money(r.ask) }}</td>
            <td>{{ money(r.gap) }}</td>
            <td>{{ money(r.risk) }}</td>
            <td>{{ stamp(r.at) }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-else class="sub">等待时间匹配且深度足够的双边报价。</p>
  </section>
  <Trials
    v-if="page === 0 || page === 4"
    :balances="labs.balances"
    :review="labs.trialReview"
    :trials="now - labs.regularTrials?.at < 360 ? labs.regularTrials?.rows : {}"
    :now="now"
    :statuses="
      Object.fromEntries((review?.rows || []).map((r) => [r.key, r.status]))
    "
    :names="
      Object.fromEntries((review?.rows || []).map((r) => [r.key, r.name]))
    "
  />
  <section class="panel study" v-if="page === 0 || page === 4">
    <div class="head">
      <h2>策略竞争与每日复盘</h2>
      <small>北京时间 {{ stamp(review?.at) }}</small>
    </div>
    <p
      v-if="!review?.rows || review?.error || now - review.at > 360"
      class="warning"
    >
      复盘待更新 {{ review?.error || "" }} · 请核对上次更新时间
    </p>
    <template v-if="review?.rows">
      <p v-if="review.initial" class="sub">
        <strong>每项验证本金 {{ money(review.initial) }}</strong>
        <span v-if="review.started">
          · 北京时间
          {{
            new Date((review.started + 28800) * 1000)
              .toISOString()
              .slice(0, 19)
              .replace("T", " ")
          }}
          开始</span
        >
        <br />普通和极速各有独立总账，分策略按相同本金对比，金额不可相加。可用余额已扣待结算成本。
      </p>
      <p class="sub">
        近 30 个完整自然日 · {{ review.active }} 项参评 ·
        {{ review.retired }} 项已淘汰 ·
        今日单列。各账本独立核算，未结算盈亏不计入排名。
      </p>
      <div class="grid">
        <table>
          <thead>
            <tr>
              <th>策略</th>
              <th>状态</th>
              <th>已结算权益</th>
              <th>浮动盈亏</th>
              <th>可用余额</th>
              <th>待结算成本</th>
              <th>结算 / 天数</th>
              <th>胜率</th>
              <th>净收益</th>
              <th>收益 / 成本</th>
              <th>最大回撤</th>
              <th>波动扣减</th>
              <th>评分</th>
              <th>近 7 日</th>
              <th>今日</th>
              <th>待结算</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="(r, i) in review.rows" :key="r.key">
              <td>{{ r.status === "参评" ? i + 1 + ". " : "" }}{{ r.name }}</td>
              <td>{{ r.status }}</td>
              <td>{{ money(r.equity) }}</td>
              <td>
                {{
                  money(marked(labs.balances, r.key, r.pending, r.locked, now))
                }}
              </td>
              <td>{{ money(r.cash) }}</td>
              <td>{{ money(r.locked) }}</td>
              <td>{{ r.n }} / {{ r.days }}</td>
              <td>{{ pct(r.hit) }}</td>
              <td>{{ money(r.net) }}</td>
              <td>{{ pct(r.roi) }}</td>
              <td>{{ money(r.draw) }}</td>
              <td>{{ money(r.uncertainty) }}</td>
              <td>{{ pct(r.score) }}</td>
              <td>{{ money(r.week) }}</td>
              <td>{{ money(r.today) }}</td>
              <td>{{ r.pending }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p class="sub">
        至少 30 笔结算、覆盖 7
        个结算日且扣减后为正才参评。评分为净收益减最大回撤、再减日净收益标准差的两倍乘以结算天数平方根，最后除以成交成本。达到样本门槛后，回撤达
        30 美元或日均盈亏加两倍标准误仍为负，停止新增模拟，旧仓继续结算。若 30
        日净亏，最近两个独立 7 日窗口各至少 30 笔、覆盖 5 天且收益成本比均不高于
        −5%，也执行淘汰。
      </p>
      <p
        class="warning"
        v-for="r in review.rows.filter((v) => v.retiredAt)"
        :key="r.key"
      >
        {{ r.name }} · {{ stamp(r.retiredAt) }} 已淘汰 · {{ r.why }}
      </p>
      <div class="head">
        <h3>按结算日复盘</h3>
        <select
          aria-label="复盘日期"
          :value="day?.day"
          @change="selected = $event.target.value"
        >
          <option v-for="h in review.history" :key="h.day" :value="h.day">
            {{ h.day }}{{ h.day === review.day ? " · 今日" : "" }}
          </option>
        </select>
      </div>
      <div class="grid" v-if="day?.rows?.length">
        <table>
          <thead>
            <tr>
              <th>策略</th>
              <th>盈利 / 结算</th>
              <th>胜率</th>
              <th>成本</th>
              <th>净收益</th>
              <th>收益 / 成本</th>
              <th>当日回撤</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="r in day.rows" :key="r.key">
              <td>{{ r.name }}</td>
              <td>{{ r.wins }} / {{ r.n }}</td>
              <td>{{ pct(r.hit) }}</td>
              <td>{{ money(r.cost) }}</td>
              <td>{{ money(r.net) }}</td>
              <td>{{ pct(r.roi) }}</td>
              <td>{{ money(r.draw) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-else class="sub">当天没有可核对的结算记录。</p>
    </template>
  </section>
</template>
<style scoped>
.study {
  padding: 18px;
  margin-bottom: 20px;
}
.study .head,
.study .sub {
  padding: 6px 0 12px;
}
.study .sub {
  line-height: 1.7;
}
.study .grid {
  overflow-x: auto;
}
.study td:first-child {
  min-width: 190px;
  max-width: 420px;
  white-space: normal;
}
.study small {
  font-size: 12px;
}
</style>
