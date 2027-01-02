<script setup>
import Trials from "./Trials.vue";
import { marked } from "./marks.js";
import { ref, computed, onMounted, onUnmounted } from "vue";
import Icon from "./Icon.vue";
const data = ref(null),
  period = ref(5),
  busy = ref(false),
  error = ref(""),
  now = ref(0);
const snap = computed(() => data.value?.snapshot);
const account = computed(() => snap.value?.account);
const model = computed(() => snap.value?.models[period.value]);
const rows = computed(
  () => snap.value?.rows.filter((r) => r.minutes === period.value) || [],
);
const expired = computed(
  () => !snap.value?.at || now.value - snap.value.at > 30,
);
const countdown = computed(() => {
  const seconds = Math.max(0, (rows.value[0]?.end || 0) - now.value);
  return seconds
    ? String(Math.floor(seconds / 60)).padStart(2, "0") +
        ":" +
        String(seconds % 60).padStart(2, "0")
    : "切换中";
});
const usd = (v) =>
  v == null
    ? "—"
    : (v < 0 ? "−" : "") +
      "$" +
      Math.abs(v).toLocaleString("en-US", {
        minimumFractionDigits: 2,
        maximumFractionDigits: 2,
      });
const price = (v) => (v == null ? "—" : (v * 100).toFixed(1) + "¢");
const rate = (v) => (v == null ? "—" : (v * 100).toFixed(1) + "%");
const tone = (v) => (v > 0 ? "up" : v < 0 ? "down" : "");
const clock = (ts) =>
  ts ? new Date((ts + 28800) * 1000).toISOString().slice(11, 19) : "—";
const side = (v) => (v === "Up" ? "涨" : "跌");
const recent = ref(false);
let timer,
  tick,
  offset = 0,
  loading = false;
async function load() {
  if (loading) return;
  loading = true;
  try {
    const r = await fetch("/api/rapid", {
      cache: "no-store",
      signal: AbortSignal.timeout(8000),
    });
    if (!r.ok) throw Error();
    data.value = await r.json();
    offset = data.value.now - Date.now() / 1000;
    now.value = data.value.now;
    error.value = "";
  } catch {
    error.value = "暂时无法读取极速模拟，正在重试。";
  } finally {
    loading = false;
  }
}
async function pause() {
  busy.value = true;
  try {
    const r = await fetch(
      "/api/control/" + (data.value.paused ? "rapid-resume" : "rapid-pause"),
      {
        method: "POST",
        headers: { "X-Paper-Control": "1" },
        signal: AbortSignal.timeout(8000),
      },
    );
    if (!r.ok) throw Error();
    await load();
  } catch {
    error.value = "操作未确认，请核对暂停状态。";
  } finally {
    busy.value = false;
  }
}
onMounted(() => {
  load();
  timer = setInterval(load, 5000);
  tick = setInterval(
    () => (now.value = Math.floor(Date.now() / 1000 + offset)),
    1000,
  );
});
onUnmounted(() => {
  clearInterval(timer);
  clearInterval(tick);
});
</script>
<template>
  <div class="rapid">
    <div class="title">
      <div>
        <h1>极速模拟</h1>
        <p>
          <i
            :class="{ warn: expired || data?.paused || data?.global_paused }"
          ></i>
          {{
            !account
              ? "等待启动"
              : expired
                ? "更新延迟"
                : data.paused || data.global_paused
                  ? "暂停开仓"
                  : "监测中"
          }}
          <b>·</b>北京时间 {{ clock(snap?.at) }}<b>·</b>仅模拟
        </p>
      </div>
      <div class="buttons" v-if="data">
        <button @click="pause" :disabled="busy">
          <Icon :name="data.paused ? 'resume' : 'pause'" />{{
            data.paused ? "恢复极速模拟" : "暂停极速模拟"
          }}
        </button>
        <button class="blue" @click="load"><Icon name="refresh" />刷新</button>
      </div>
    </div>
    <div v-if="error" role="alert" class="warning">{{ error }}</div>
    <div class="warning" v-if="data?.global_paused">
      总开关已暂停，请到运行总览恢复模拟。已有订单仍会核对结果。
    </div>
    <section class="panel empty" v-if="!account">
      等待极速模拟进程发布首批行情，暂不显示账户数字。
    </section>
    <template v-else>
      <div class="warning" v-if="expired">
        最近一次快照已超过 30 秒，以下为历史记录。
      </div>
      <div class="warning" v-if="Object.keys(snap.errors).length">
        部分任务等待重试 ·
        {{
          Object.entries(snap.errors)
            .map(([k, v]) => k + " " + v)
            .join(" · ")
        }}。无有效报价时跳过开仓。
      </div>
      <section class="summary">
        <div>
          <small>极速严格账户权益 · 已结算</small
          ><strong>{{ usd(account.initial + account.pnl) }}</strong
          ><small>独立本金 {{ usd(account.initial) }}</small>
        </div>
        <div>
          <small>可用资金</small><em>{{ usd(account.cash) }}</em
          ><small>待结算 {{ usd(account.locked) }}</small>
        </div>
        <div>
          <small>累计净盈亏</small><em>{{ usd(account.pnl) }}</em
          ><small
            >今日 {{ usd(account.day) }} · 浮动
            {{
              usd(
                marked(
                  data.balances,
                  "rapid",
                  account.active,
                  account.locked,
                  now,
                ),
              )
            }}</small
          >
        </div>
        <div>
          <small>成交胜率</small
          ><em>{{
            account.closed ? rate(account.wins / account.closed) : "—"
          }}</em
          ><small
            >已结算 {{ account.closed }} 笔 · 盈 {{ account.wins }} 笔</small
          >
        </div>
        <div>
          <small>最大已结算回撤</small><em>{{ usd(account.draw) }}</em
          ><small>持仓 {{ account.active }} / {{ account.cap }} 笔</small>
        </div>
      </section>
      <section class="panel">
        <div class="head">
          <h2>涨跌盘口</h2>
          <div class="tabs">
            <button
              v-for="m in [5, 15]"
              :key="m"
              :class="{ selected: period === m }"
              @click="period = m"
            >
              {{ m }} 分钟
            </button>
          </div>
        </div>
        <div class="strip">
          <span
            >距本场截止 <strong>{{ expired ? "—" : countdown }}</strong></span
          ><span
            >有效报价
            {{
              expired
                ? 0
                : rows.filter(
                    (r) => r.source && now - r.stamp <= 12 && r.end > now,
                  ).length
            }}
            / {{ rows.length }}</span
          ><span>每场至多一次模拟成交</span>
        </div>
        <div class="grid">
          <table>
            <thead>
              <tr>
                <th>币种</th>
                <th>买涨报价</th>
                <th>买跌报价</th>
                <th>预测上涨</th>
                <th>信号处理</th>
                <th>行情来源</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="r in rows" :key="r.slug">
                <td>
                  <a
                    :href="
                      'https://polymarket.com/event/' +
                      encodeURIComponent(r.slug)
                    "
                    target="_blank"
                    rel="noopener"
                    >{{ r.coin }} <Icon name="external"
                  /></a>
                </td>
                <td class="up">
                  {{
                    expired || now - r.stamp > 12 || r.end <= now
                      ? "—"
                      : price(r.up)
                  }}
                </td>
                <td class="down">
                  {{
                    expired || now - r.stamp > 12 || r.end <= now
                      ? "—"
                      : price(r.down)
                  }}
                </td>
                <td>
                  {{ rate(r.p) }}<small v-if="r.model">{{ r.model }}</small>
                </td>
                <td>
                  <span :class="['badge', { yes: r.order }]">{{
                    r.order
                      ? "买" + side(r.order.side) + " " + usd(r.order.cost)
                      : r.status
                  }}</span>
                </td>
                <td>
                  {{ r.source || "—"
                  }}<small v-if="r.stamp">{{ clock(r.stamp) }}</small>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <p v-if="account.block" class="warning">
          {{ account.block }}，现有持仓继续结算。
        </p>
        <p class="sub bottom">
          每笔含费 5～10 美元，复核净优势至少 3.5 美分。每 10
          秒核对到期结果，官方确认后入账。最近核对 {{ clock(snap.reviewed) }}。
        </p>
      </section>
      <Trials
        :balances="data.balances"
        :period="period"
        :review="data.trialReview"
        :trials="expired ? {} : snap.trials"
        :now="now"
        :statuses="data.experimentStatus"
        :paused="data.global_paused || data.paused"
      />
      <section class="panel" v-if="model">
        <div class="head">
          <h2>{{ period }} 分钟模型验证</h2>
          <span class="badge">{{ model.using }}</span>
        </div>
        <p class="sub">
          {{ model.reason }} · 训练与验证共 {{ model.n }} 条 · 最少
          {{ model.minimum }} 条 · 验证集 {{ model.valid }} 条
        </p>
        <div class="models">
          <div
            v-for="name in ['市场中价', '盘口动量', 'LightGBM', 'CatBoost']"
            :key="name"
          >
            <small>{{ name }}</small><em>{{
              model.scores[name]?.toFixed(4) ?? "—"
            }}</em>
          </div>
        </div>
        <p class="sub">
          Brier 误差越低越好。{{
            model.verified ? "通过前瞻验证" : "仅观察，未通过前瞻验证禁止开仓"
          }}。预测概率不代表实际收益。
        </p>
      </section>
      <section class="panel">
        <div class="head">
          <h2>极速严格账户 · 模拟成交</h2>
          <small>持仓和最近 50 笔结算</small>
        </div>
        <div class="grid" v-if="account.orders.length">
          <table>
            <thead>
              <tr>
                <th>合约</th>
                <th>开仓 / 截止</th>
                <th>方向 · 份额</th>
                <th>含费成本</th>
                <th>手续费</th>
                <th>结果</th>
                <th>净盈亏</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="r in account.orders" :key="r.slug">
                <td>
                  <a
                    :href="
                      'https://polymarket.com/event/' +
                      encodeURIComponent(r.slug)
                    "
                    target="_blank"
                    rel="noopener"
                    >{{ r.coin }} · {{ r.minutes }} 分钟</a
                  ><small>{{ r.model }}</small>
                </td>
                <td>{{ clock(r.order.opened) }} / {{ clock(r.end) }}</td>
                <td>{{ side(r.order.side) }} · {{ r.order.qty }}</td>
                <td>{{ usd(r.order.cost) }}</td>
                <td>{{ usd(r.order.fee) }}</td>
                <td>
                  {{
                    !r.closed
                      ? "待结算"
                      : r.label === 0.5
                        ? "平分"
                        : r.label
                          ? "涨"
                          : "跌"
                  }}
                </td>
                <td :class="tone(r.pnl)">{{ usd(r.pnl) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <div v-else class="empty">
          暂无成交。只记录满足深度、费后优势和二次核价要求的模拟订单。
        </div>
      </section>
      <section class="panel">
        <div class="head">
          <h2>每小时复盘</h2>
          <button class="plain" @click="recent = !recent">
            {{ recent ? "收起" : "展开 24 小时" }}
          </button>
        </div>
        <p class="sub">
          按北京时间结算小时统计。预测命中含未成交观察，胜率与回撤仅计算已结算交易。
        </p>
        <div class="grid">
          <table>
            <thead>
              <tr>
                <th>小时</th>
                <th>命中 / 预测</th>
                <th>盈利 / 结算</th>
                <th>成交胜率</th>
                <th>净盈亏</th>
                <th>小时内回撤</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="g in account.hours.slice(0, recent ? 24 : 4)"
                :key="g.hour"
              >
                <td>
                  {{ g.hour.slice(5) }}
                  {{ g.hour === account.hour ? "· 本小时" : "" }}
                </td>
                <td>{{ g.hits }} / {{ g.pred }}</td>
                <td>{{ g.wins }} / {{ g.n }}</td>
                <td>{{ g.n ? rate(g.wins / g.n) : "—" }}</td>
                <td :class="tone(g.pnl)">{{ usd(g.pnl) }}</td>
                <td>{{ usd(g.draw) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>
      <footer>
        仅模拟 · 不连接钱包 · 单日净亏损达 30 美元或累计净亏损达 100
        美元停止开仓
      </footer>
    </template>
  </div>
</template>
<style scoped>
.summary,
.models,
.strip {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 18px;
}
.summary {
  background: linear-gradient(115deg, #11254a, #1d4672 70%, #115b71);
  border-radius: 15px;
  color: white;
  padding: 26px;
  margin-bottom: 20px;
}
.summary > div,
.models > div {
  flex: 1;
  min-width: 120px;
  display: grid;
  gap: 5px;
}
.summary > div:first-child {
  flex: 1.35;
}
.summary strong {
  font-size: 30px;
}
.summary em,
.models em {
  font-size: 20px;
  font-style: normal;
  font-weight: 650;
}
.summary small {
  color: #d2e3f9;
}
.models {
  padding: 0 22px 16px;
}
.strip {
  padding: 0 22px 15px;
  color: var(--dim);
  font-size: 13px;
}
.strip strong {
  color: var(--blue);
  font-size: 17px;
  margin-left: 4px;
}
.rapid td:first-child {
  min-width: 110px;
}
.rapid table a {
  font-weight: 650;
}
@media (max-width: 700px) {
  .summary,
  .models {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 14px;
    padding: 16px;
  }
  .summary > div:first-child {
    grid-column: 1/-1;
  }
  .summary em,
  .models em {
    font-size: 17px;
  }
  .summary > div,
  .models > div {
    min-width: 0;
  }
  .strip {
    padding-inline: 15px;
    gap: 8px;
  }
}
</style>
