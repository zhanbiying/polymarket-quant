<script setup>
import { computed, ref } from "vue";

const props = defineProps({ report: Object, labels: Object, now: Number });
const keys = computed(() => Object.keys(props.labels).filter(k => props.report.risk?.rows?.[k]));
const selected = ref(keys.value[0] || "");
const key = computed(() => keys.value.includes(selected.value) ? selected.value : keys.value[0]);
const row = computed(() => props.report.risk.rows[key.value]);
const side = ref("Up");
const directions = { Up: "买涨", Down: "买跌" };
const dimensions = { coin: "币种", regime: "行情", remaining: "剩余时间" };
const dimension = ref("coin");
const slice = computed(() => row.value.slices[side.value]?.[dimension.value] || {});
const window = ref("7");
const validation = computed(() => row.value.sides[side.value][window.value]);
const model = computed(() => ({ lgb: "LightGBM", cat: "CatBoost" })[key.value?.split("_")[1]]);
const training = computed(() => props.report.training?.[key.value?.split("_").at(-1)]);
const minutes = computed(() => training.value?.scores?.[model.value]?.[side.value] || {});
const approved = computed(() => Object.entries(minutes.value).filter(([, v]) => v.passed)
  .map(([m]) => Number(m) + 1).join("、"));
const stale = computed(() => props.now < props.report.at || props.now - props.report.at > 150);
const money = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
const stamp = t => new Date((t + 28800) * 1000).toISOString().slice(5, 19).replace("T", " ");
const result = v => !v.ready ? "样本不足" : v.passed ? "通过" : "未通过";
</script>

<template>
  <details v-if="row" class="risk-review">
    <summary>开仓检查与模拟复盘 <small>{{ stamp(report.at) }} 北京时间</small></summary>
    <div class="filters">
      <select v-model="selected" aria-label="选择风控策略">
        <option value="" disabled>选择策略</option>
        <option v-for="k in keys" :key="k" :value="k">{{ labels[k] }}</option>
      </select>
      <strong>{{ stale ? "等待更新" : row.status }}</strong>
    </div>
    <p class="sub">
      近 24 小时已结算 {{ money.format(row.net) }}，待结算成本 {{ money.format(row.locked) }}。
      净亏损达 {{ money.format(report.risk.limit) }} 时暂停开仓，原有仓位继续结算。
      计入新订单和待结算成本后可能超限的信号只记录预测。
    </p>
    <p class="sub">
      近 24 小时结算及待结算 · 买涨 {{ row.counts.Up }} 笔，买跌 {{ row.counts.Down }} 笔。
      <strong v-if="row.bias">{{ directions[row.bias] }}过于集中，该方向暂停开仓。</strong>
      <template v-if="model">
        {{ training?.reason || "等待分时训练" }} · {{ model }} 分时训练已收集 {{ training?.contracts || 0 }} 个已结算合约，至少需要 140 个。
      </template>
    </p>
    <div class="periods">
      <button v-for="d in ['1','7','30']" :key="d" :aria-pressed="window === d" @click="window = d">
        <span>近 {{ d }} 天 · 本轮已结算 {{ row.windows[d]?.n || 0 }} 笔</span>
        <b>{{ money.format(row.windows[d]?.net || 0) }}</b>
      </button>
    </div>
    <div class="filters">
      <button v-for="(title, s) in directions" :key="s" @click="side = s" :aria-pressed="side === s">{{ title }}</button>
      <span>近 {{ window }} 天独立验证</span>
      <strong>开仓条件 · {{ row.reasons[side] || "方向通过，仍须逐笔复核" }}</strong>
    </div>
    <p class="sub">
      <template v-if="validation">
        {{ validation.n }} 条预测 · {{ validation.periods }} 个截止时间 · 命中 {{ validation.wins }} 次 ·
        样本净盈亏 {{ money.format(validation.net) }} · 概率误差 {{ validation.brier.toFixed(4) }}
        （盘口中价 {{ validation.market.toFixed(4) }}，越低越好）。
      </template>
      <template v-else>尚无已确认的独立验证结果。</template>
      <template v-if="model">入场分钟验证通过 {{ approved ? "第 " + approved + " 分钟" : "0 个时段" }}。</template>
    </p>
    <div class="filters">
      <select v-model="dimension" aria-label="选择分组">
        <option v-for="(title, dim) in dimensions" :key="dim" :value="dim">{{ title }}</option>
      </select>
      <span>近 7 天 · {{ directions[side] }}分组</span>
    </div>
    <div v-if="Object.keys(slice).length" class="grid">
      <table aria-label="分组验证">
        <thead><tr><th>{{ dimensions[dimension] }}</th><th>命中 / 预测</th><th>样本净盈亏</th><th>模型误差</th><th>盘口误差</th><th>验证</th></tr></thead>
        <tbody><tr v-for="(v, name) in slice" :key="name">
          <td>{{ name }}</td><td>{{ v.wins }} / {{ v.n }}</td><td>{{ money.format(v.net) }}</td>
          <td>{{ v.brier.toFixed(4) }}</td><td>{{ v.market.toFixed(4) }}</td><td>{{ result(v) }}</td>
        </tr></tbody>
      </table>
    </div>
    <p class="sub">方向验证至少需近 7 天 30 个样本和 10 个截止时间，扣费后盈利且误差低于盘口中价。近 1 天和分组样本充足时也要通过。验证包含被拦截的预测，样本盈亏不计入账户。</p>
  </details>
</template>

<style scoped>
.risk-review { border-top: 1px solid var(--line); padding-bottom: 6px; }
summary { cursor: pointer; padding: 14px 22px; font-weight: 600; color: var(--blue); }
summary small { display: inline-block; margin-left: 12px; font-weight: 400; }
.filters, .periods { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; padding: 4px 22px 14px; font-size: 13px; }
select,button { font: inherit; color: inherit; border: 1px solid var(--line); border-radius: 8px; padding: 8px 12px; background: white; cursor: pointer; }
.periods button { flex: 1 1 170px; text-align: left; }
.periods b { display: block; margin-top: 5px; font-size: 17px; }
button[aria-pressed="true"] { color: var(--blue); border-color: currentColor; background: #f3f7ff; }
.grid { overflow: auto; }
table { min-width: 590px; }
</style>
