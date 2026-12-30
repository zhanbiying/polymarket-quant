<script setup>
defineProps({ labs: Object, page: Number, now: Number });
const money = (n) =>
  n == null ? "—" : (n < 0 ? "−" : "") + "$" + Math.abs(n).toFixed(2);
const pct = (n) => (n == null ? "—" : (100 * n).toFixed(2) + "%");
const stamp = (n) =>
  n
    ? new Date((n + 28800) * 1000).toISOString().slice(5, 19).replace("T", " ")
    : "尚未更新";
</script>
<template>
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
      根据合约指定的机场，比较 GFS、ICON、ECMWF
      的逐小时预报。独立观察账本，不计入普通模拟。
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
