<script setup>
import { computed } from "vue";
import RiskReview from "./RiskReview.vue";
import TrialReview from "./TrialReview.vue";
import { fresh } from "./marks.js";
const props = defineProps({
  balances: Object,
  now: Number,
  period: Number,
  trials: Object,
  review: Object,
  statuses: Object,
  paused: Boolean,
  names: Object,
});
const fast = { momentum: "盘口动量", lgb: "LightGBM", cat: "CatBoost" };
const labels = computed(() => {
  const all = {};
  for (const m of props.period ? [props.period] : [5, 15]) {
    for (const [k, name] of Object.entries(fast))
      all["trial_" + k + "_" + m] = props.period
        ? name
        : name + " · " + m + " 分钟";
  }
  if (!props.period)
    Object.assign(all, {
      spot_lead_5: "现货领先 · 5 分钟",
      spot_lead_15: "现货领先 · 15 分钟",
      horizon: "跨周期配对",
      logic: "全市场组合逻辑",
      fair15: "公允价值 · 15 分钟",
      fair5: "公允价值 · 5 分钟",
      adaptive: "自适应做市",
      prob_weather: "普通实验 · 天气",
      prob_economy: "普通实验 · 经济",
      wx04: "气象 · 4%",
      weather: "气象 · 8%",
      wx12: "气象 · 12%",
    });
  return all;
});
const rows = computed(() =>
  Object.entries(labels.value).map(([key, name]) => ({
    key,
    name,
    ...props.balances?.rows?.[key],
  })),
);
const history = computed(() =>
  (props.balances?.recent || [])
    .filter((o) => !props.period || labels.value[o.key])
    .slice(0, props.period ? 8 : 30),
);
const valid = computed(() => fresh(props.balances, props.now));
const amt = new Intl.NumberFormat("en-US", {
  currency: "USD",
  style: "currency",
});
const usd = (v) => (v == null ? "—" : amt.format(v));
const tone = (v) => (v > 0 ? "gain" : v < 0 ? "loss" : "");
const stamp = (t) =>
  t
    ? new Date((t + 28800) * 1000).toISOString().slice(5, 19).replace("T", " ")
    : "—";
function status(k) {
  if (props.statuses?.[k] === "淘汰") return "已淘汰";
  if (props.paused) return "已暂停";
  const report = props.review;
  const risk = report?.risk?.rows?.[k];
  if (risk) {
    if (props.now - report.at > 150 || props.now < report.at) return "等待风控复盘";
    if (risk.blocked || risk.status === "风险额度不足") return risk.status;
    if (risk.bias) return (risk.bias === "Up" ? "买涨" : "买跌") + "集中 · 限制该方向";
    const last = props.trials?.[k]?.status || report.trials?.[k]?.status;
    if (["分时训练暂不可用", "积累分时样本", "等待有效训练"].includes(last)) return last;
    if (risk.status !== "按方向复核") return risk.status;
    return props.trials?.[k]?.status || report.trials?.[k]?.status || risk.status;
  }
  return props.trials?.[k]?.status || props.statuses?.[k] || "等待更新";
}
</script>
<template>
  <section class="panel experiments">
    <div class="head">
      <h2>{{ period ? "即时实验 · " + period + " 分钟" : "独立模拟实验" }}</h2>
      <small>{{ stamp(balances?.atQuotes) }} 北京时间</small>
    </div>
    <p class="sub">
      每项独立本金 $10,000.00，使用新行情模拟，盈亏仅计入各自账本。{{
        period
          ? "上方严格账户仍需通过验证。下表显示本次启动以来最近一次检查。"
          : "跨周期、组合、公允价值和自适应做市各自验证。8% 为原气象对照组。"
      }}
    </p>
    <p class="warning" v-if="!valid">
      正在等待最新估值。历史结算保留，暂不显示浮动盈亏。
    </p>
    <div class="scroll">
      <table aria-label="实验账户">
        <thead>
          <tr>
            <th>策略</th>
            <th>成交 / 待结算</th>
            <th>已结算盈亏</th>
            <th>浮动盈亏</th>
            <th>估算权益</th>
            <th>可用余额</th>
            <th>已赢 / 已结算</th>
            <th>检查状态</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="r in rows" :key="r.key">
            <td>{{ r.name }}</td>
            <td>
              {{
                r.closed == null
                  ? "—"
                  : r.closed + r.pending + " / " + r.pending
              }}
            </td>
            <td :class="tone(r.pnl)">{{ usd(r.pnl) }}</td>
            <td :class="valid ? tone(r.floating) : ''">
              {{
                valid && r.missing
                  ? r.missing + " 笔待估值"
                  : usd(valid ? r.floating : null)
              }}
            </td>
            <td>{{ usd(valid ? r.equity : null) }}</td>
            <td>{{ usd(r.cash) }}</td>
            <td>{{ r.closed == null ? "—" : r.wins + " / " + r.closed }}</td>
            <td>
              {{ status(r.key)
              }}<small v-if="trials?.[r.key]?.evaluated"
                >已检查 {{ trials[r.key].evaluated }} 次</small
              >
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <p class="sub">
      估算权益包含浮动盈亏，按近期买盘扣除退出费用和缓冲估算。报价缺失、深度不足或等待公布结果时显示「—」。
    </p>
    <RiskReview v-if="review?.risk" :report="review" :labels="labels" :now="now" />
    <TrialReview v-if="review?.at" :key="period || 0" :report="review" :names="labels" :trials="trials" :now="now" />
    <details v-if="history.length" :open="!!period">
      <summary>最近模拟成交 · {{ history.length }} 笔</summary>
      <div class="scroll history">
        <table aria-label="实验成交">
          <thead>
            <tr>
              <th>开仓时间</th>
              <th>策略</th>
              <th>市场</th>
              <th>方向 / 份数</th>
              <th>成本</th>
              <th>净盈亏</th>
              <th>状态</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="o in history" :key="o.key + ':' + o.id">
              <td>{{ stamp(o.opened) }}</td>
              <td>{{ labels[o.key] || names?.[o.key] || o.key }}</td>
              <td class="question">{{ o.title }}</td>
              <td>{{ o.side }} / {{ o.qty }}</td>
              <td>{{ usd(o.cost) }}</td>
              <td>{{ usd(o.closed ? o.pnl : valid ? o.floating : null) }}</td>
              <td>
                {{
                  o.closed ? "已结算" : now >= o.end ? "待公布结果" : "持仓中"
                }}
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </details>
    <p v-else class="sub">
      最近暂无实验成交。满足报价、费用及风控要求后才会记录。
    </p>
  </section>
</template>
<style scoped>
.experiments {
  margin-bottom: 20px;
  min-width: 0;
}
.scroll {
  overflow: auto;
  max-width: 100%;
}
.scroll table {
  min-width: 960px;
}
.scroll td:first-child,
.scroll th:first-child {
  position: sticky;
  left: 0;
  background: white;
  font-weight: 600;
}
.scroll th:first-child {
  background: #f6f8fc;
}
.scroll th,
.scroll td {
  white-space: nowrap;
}
.scroll .question {
  min-width: 240px;
  max-width: 340px;
  white-space: normal;
}
.history {
  max-height: 320px;
}
.gain {
  color: #007666;
}
.loss {
  color: #bc3839;
}
summary {
  cursor: pointer;
  font-weight: 600;
  color: #2452df;
  padding: 12px 18px 18px;
}
@media (max-width: 640px) {
  .experiments .head {
    flex-wrap: wrap;
    gap: 6px;
  }
  .scroll td,
  .scroll th {
    padding: 10px;
  }
}
</style>
