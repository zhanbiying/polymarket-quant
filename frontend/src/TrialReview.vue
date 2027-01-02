<script setup>
import { computed, ref } from "vue";

const props = defineProps({
  report: Object,
  names: Object,
  now: Number,
  trials: Object,
});
const selected = ref(Object.keys(props.names).find(k => props.report.rows?.[k]) || "");
const choices = computed(() => Object.keys(props.names).filter(k => props.report.rows?.[k]));
const key = computed(() => choices.value.includes(selected.value) ? selected.value : choices.value[0]);
const row = computed(() => props.report.rows?.[key.value]);
const current = computed(() => props.trials?.[key.value] || props.report.trials?.[key.value]);
const check = computed(() => current.value?.check);
const pairs = computed(() => (props.report.pairs || []).filter(p => [p.a, p.b].includes(key.value)));
const stale = computed(() => props.now - props.report.at > 150 || props.now < props.report.at);
const pct = n => n == null ? "—" : (100 * n).toFixed(1) + "%";
const stamp = t => new Date((t + 28800) * 1000).toISOString().slice(5, 19).replace("T", " ");
const money = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
</script>

<template>
  <details v-if="row" class="review">
    <summary>
      极速策略复盘 · {{ stale ? "等待更新" : "行情" + report.regime }}
      <small v-if="!stale && report.ratio != null">近期平均收涨占比 {{ pct(report.ratio) }}</small>
    </summary>
    <div class="tools">
      <select v-model="selected" aria-label="选择复盘策略">
        <option v-for="k in choices" :key="k" :value="k">{{ names[k] }}</option>
      </select>
      <small>近 24 小时 · 北京时间 {{ stamp(report.at) }}</small>
    </div>
    <p class="warning" v-if="stale">复盘数据已过期，下表保留上次记录。</p>
    <p v-if="row.executed" class="sub">
      本轮新规则模拟成交已结算 {{ row.executed.n }} 笔，赢 {{ row.executed.wins }} 笔，
      净盈亏 <strong :class="{ up: row.executed.pnl > 0, down: row.executed.pnl < 0 }">{{ money.format(row.executed.pnl) }}</strong>。
      下表另列原规则候选信号，便于对照。
    </p>
    <p v-if="check" class="sub">
      最近复核 {{ stamp(check.checked) }} · {{ check.coin }} 买{{ check.side === "Up" ? "涨" : "跌" }} ·
      当时行情{{ check.regime }} · 原始 {{ pct(check.raw) }} · 候选校准 {{ pct(check.candidate) }} ·
      采用 {{ pct(check.adjusted) }} · 最低净优势 {{ (check.required * 100).toFixed(2) }} 美分/份
    </p>
    <p class="sub">
      {{ row.enabled ? "部分或全部方向通过校准对照" : "校准对照中，沿用原概率" }} ·
      <template v-if="row.calibratedSides?.length">启用方向 {{ row.calibratedSides.map(s => s === "Up" ? "买涨" : "买跌").join("、") }} · </template>
      {{ row.checks }} 次有调整的预测，覆盖 {{ row.periods }} 个截止时间。
      <template v-if="row.checks">
        概率误差（越低越好）原始 {{ row.before.toFixed(4) }}，候选 {{ row.after.toFixed(4) }}。
      </template>
      本次启动以来因优势不足过滤 {{ current?.filtered || 0 }} 次，同场同向去重 {{ current?.duplicates || 0 }} 次。
    </p>
    <div class="grid">
      <table aria-label="行情与入场时段表现">
        <thead>
          <tr><th>行情 / 开场后时段</th><th>样本</th><th>平均原预测</th><th>实际命中率</th><th>样本净盈亏</th></tr>
        </thead>
        <tbody>
          <tr v-for="r in [...row.markets, ...row.windows]" :key="r.label">
            <td>{{ r.label }}</td><td>{{ r.n }}</td><td>{{ pct(r.forecast) }}</td>
            <td>{{ r.n ? pct(r.hits / r.n) : "—" }}</td>
            <td :class="{ up: r.pnl > 0, down: r.pnl < 0 }">{{ r.n ? money.format(r.pnl) : "—" }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <div class="pairs">
      <span v-for="p in pairs" :key="p.a + p.b">
        与 {{ names[p.a === key ? p.b : p.a] }} 同向 {{ p.same }}/{{ p.common }}
        （{{ pct(p.same / p.common) }}） · {{ p.linked ? "已启用去重" : "独立观察" }}
      </span>
      <span v-if="!pairs.length">等待共同盘口的结算结果</span>
    </div>
    <p class="sub">
      行情取近期已公布的 5 分钟合约结果，每场只看首次信号。各时段分别记录首次通过原规则复核的报价，
      包括未开仓的信号。{{ report.legacy ? "窗口内含 " + report.legacy + " 条旧版成交样本，旧记录缺少其他时段的报价。" : "" }}
      两组样本会重叠，样本盈亏不会重复计入账户。
    </p>
  </details>
</template>

<style scoped>
.review { border-top: 1px solid var(--line); }
summary { padding: 14px 22px; color: var(--blue); font-weight: 600; cursor: pointer; }
summary small { display: inline-block; margin-left: 10px; font-weight: 400; }
.tools, .pairs { display: flex; align-items: center; flex-wrap: wrap; gap: 8px 20px; padding: 0 22px 16px; }
.pairs { padding-top: 16px; font-size: 13px; }
select { max-width: 100%; padding: 7px 10px; border: 1px solid var(--line); border-radius: 8px;
  font: inherit; font-weight: 600; color: inherit; background: white; }
.grid { overflow-x: auto; }
td, th { padding-block: 9px; }
td:first-child { min-width: 145px; }
tr:nth-child(5) td { border-top: 2px solid var(--line); }
</style>
