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
