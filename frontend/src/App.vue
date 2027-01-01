<script setup>
import { ref, computed, onMounted, onUnmounted } from "vue";
import { marked } from "./marks.js";
import Studies from "./Studies.vue";
import Rapid from "./Rapid.vue";
import Icon from "./Icon.vue";
const pages = ["运行总览", "套利扫描", "概率模型", "钱包追踪", "模拟账本", "极速模拟"];
const page = ref(0),
  data = ref(),
  error = ref(""),
  note = ref(""),
  busy = ref(false);
const pair = ref("同市场合并"),
  subject = ref("天气"),
  selection = ref(""),
  hover = ref(null);
const fmt = (v, d = 2) =>
  v == null
    ? "—"
    : Number(v).toLocaleString("en-US", {
        minimumFractionDigits: d,
        maximumFractionDigits: d,
      });
const usd = (v) =>
  v == null ? "—" : (v < 0 ? "−" : "") + "$" + fmt(Math.abs(v));
const pct = (v, d = 1) => (v == null ? "—" : fmt(v * 100, d) + "%");
const cents = (v) => (v == null ? "—" : fmt(v * 100, 2) + "¢");
const time = (ts) =>
  ts
    ? new Date(ts * 1000).toLocaleTimeString("zh-CN", {
        timeZone: "Asia/Shanghai",
        hour12: false,
      })
    : "—";
const date = (ts) =>
  ts
    ? new Date((ts + 28800) * 1000).toISOString().slice(5, 10) +
      " " +
      time(ts).slice(0, 5)
    : "—";
const tone = (v) => (v > 0 ? "up" : v < 0 ? "down" : "");
const link = (slug) =>
  "https://polymarket.com/event/" + encodeURIComponent(slug);
const account = computed(() => data.value.account);
const risk = computed(() => account.value.risk);
const directional = computed(() => account.value.strategies.find(s => s.name === "概率偏差"));
const trials = computed(() => data.value.evidence?.[subject.value] || {});
const recent = computed(() => data.value.history.slice(0, 32).reverse());
const tick = computed(() => recent.value[hover.value] || recent.value.at(-1));
const markets = computed(() =>
  data.value.market
    .filter((r) => r.kind === pair.value)
    .slice(0, page.value === 0 ? 5 : 12),
);
const focus = computed(() => data.value.focus[subject.value]);
const wallets = computed(() => data.value.wallets.rows || []);
const chosen = computed(
  () =>
    wallets.value.find((w) => w.address === selection.value) ||
    wallets.value[0],
);
const faults = computed(() =>
  Object.entries(data.value.health).filter(([, v]) => v?.error),
);
const status = computed(() =>
  error.value
    ? "连接中断"
    : data.value.paused
      ? "模拟已暂停"
      : !data.value.latest
        ? "启动采集"
        : data.value.now - data.value.latest.at > 90
          ? "更新延迟"
          : "正在扫描",
);
let timer, notice;
function message(v) {
  note.value = v;
  clearTimeout(notice);
  notice = setTimeout(() => (note.value = ""), 3500);
}
async function load() {
  try {
    const response = await fetch("/api/state", {
      cache: "no-store",
      signal: AbortSignal.timeout(8000),
    });
    if (!response.ok) throw Error();
    data.value = await response.json();
    error.value = "";
  } catch {
    error.value = "连接失败，正在重试。页面保留上次成功的数据。";
  }
}
async function action(cmd) {
  busy.value = true;
  try {
    const r = await fetch("/api/control/" + cmd, {
      method: "POST",
      headers: { "X-Paper-Control": "1" },
      signal: AbortSignal.timeout(8000),
    });
    if (!r.ok) throw Error(r.status === 429 ? "请稍后再刷新" : "操作失败");
    await load();
    message(
      {
        pause: "已暂停新增模拟交易，继续跟踪和结算",
        resume: "已恢复模拟交易",
        refresh: "已请求扫描下一批市场",
      }[cmd],
    );
  } catch (e) {
    message(e.message);
  } finally {
    busy.value = false;
  }
}
function go(i) {
  page.value = i;
  window.location.hash = ["overview", "scanner", "models", "wallets", "ledger", "rapid"][
    i
  ];
  window.scrollTo(0, 0);
}
function route() {
  page.value = Math.max(
    0,
    ["#overview", "#scanner", "#models", "#wallets", "#ledger", "#rapid"].indexOf(
      location.hash,
    ),
  );
  if (page.value !== 5 && timer) load();
}
onMounted(() => {
  route();
  window.addEventListener("hashchange", route);
  if (page.value !== 5) load();
  timer = setInterval(() => { if (page.value !== 5) load(); }, 10000);
});
onUnmounted(() => {
  clearInterval(timer);
  clearTimeout(notice);
  window.removeEventListener("hashchange", route);
});
</script>
<template>
  <header>
    <div class="navrow">
      <div class="brand">
        <svg viewBox="0 0 38 38" width="35">
          <rect width="38" height="38" rx="11" fill="#2355ed" />
          <path
            fill="white"
            d="M8 27V13l6-3v14zm8 2V15l6-3v14zm8-5V10l6-3v14z"
          /></svg
        >Poly<span>Quant</span>
      </div>
      <nav>
        <button
          v-for="(name, i) in pages"
          :key="name"
          :class="{ active: page === i }"
          @click="go(i)"
        >
          <Icon :name="name" />{{ name }}
        </button>
      </nav>
      <div class="mode"><i></i>仅模拟</div>
    </div>
  </header>
  <div v-if="note" class="toast" role="status">{{ note }}</div>
  <main>
    <Rapid v-if="page === 5" />
    <template v-else>
    <div v-if="error" class="warning">{{ error }}</div>
    <div class="title">
      <div>
        <h1>{{ pages[page] }}</h1>
        <p v-if="data">
          <i :class="{ warn: status !== '正在扫描' }"></i>{{ status
          }}<b>·</b>北京时间 {{ account.today }}
          {{ time(data.latest?.at) }} 更新
        </p>
      </div>
      <div v-if="data" class="buttons">
        <button
          @click="action(data.paused ? 'resume' : 'pause')"
          :disabled="busy"
        >
          <Icon :name="data.paused ? 'resume' : 'pause'" />{{
            data.paused ? "恢复模拟" : "暂停模拟"
          }}</button
        ><button class="blue" @click="action('refresh')" :disabled="busy">
          <Icon name="refresh" />刷新扫描
        </button>
      </div>
    </div>
    <template v-if="data">
      <div v-if="faults.length" class="warning">
        部分数据更新失败，保留上次记录。{{
          faults.map(([k, v]) => k + " " + v.error).join(" · ")
        }}
      </div>
      <Studies v-if="page !== 0" :labs="data.labs || {}" :now="data.now" :page="page" />
      <template v-if="page === 0">
        <a class="rapid-entry panel" href="#rapid" @click.prevent="go(5)"><Icon name="极速模拟" />极速模拟<span>7 个币种 · 5 / 15 分钟 · 独立模拟账户</span><Icon name="arrow" /></a>
        <section class="hero">
          <div class="balance">
            <small>普通严格账户权益 · 已结算</small
            ><strong>{{ usd(account.initial + account.pnl) }}</strong>
            <div class="metrics">
              <div>
                <small>可用资金</small><em>{{ usd(account.cash) }}</em>
              </div>
              <div>
                <small>未结算成本</small><em>{{ usd(account.locked) }}</em>
              </div>
              <div>
                <small>累计净盈亏</small><em>{{ usd(account.pnl) }}</em>
                <small>浮动 {{ usd(marked(data.labs?.balances, "normal", account.active, account.locked, data.now)) }}</small>
              </div>
            </div>
          </div>
          <div class="chart">
            <div class="chartTitle">
              <span>逐批报价覆盖</span
              ><span v-if="tick"
                >{{ tick.source }} · {{ time(tick.at) }} · {{ tick.quoted }} /
                {{ tick.markets }}</span
              >
            </div>
            <div class="bars" @mouseleave="hover = null">
              <button
                v-for="(s, i) in recent"
                :key="i"
                @mouseenter="hover = i"
                @focus="hover = i"
                :title="
                  s.source +
                  ' ' +
                  time(s.at) +
                  ' · ' +
                  s.quoted +
                  '/' +
                  s.markets
                "
                :class="{ highlight: i === (hover ?? recent.length - 1) }"
              >
                <div
                  :style="{ height: (100 * s.quoted) / (s.markets || 1) + '%' }"
                ></div>
              </button>
              <span v-if="!recent.length">等待第一批订单簿</span>
            </div>
            <div class="legend">
              <span>满足深度与时效的双边报价</span
              ><span>最近 {{ recent.length }} 批</span>
            </div>
          </div>
        </section>
        <section class="panel limits" v-if="risk">
          <div class="head">
            <h2>V{{ risk.version }} 模拟风控</h2>
            <span class="badge" :class="{ yes: !data.paused && !risk.block }">
              {{ data.paused ? "模拟已暂停" : risk.block ? "停止开仓" : "仅限已验证信号" }}
            </span>
          </div>
          <div class="risk-grid">
            <div><small>方向额度剩余 / 总额</small>
              <em>{{ usd(account.direction_budget) }} / {{ usd(risk.direction_pool) }}</em></div>
            <div><small>单笔成本上限 · 含费用</small>
              <em>{{ usd(risk.max_order) }}</em></div>
            <div><small>待结算 / 持仓上限</small>
              <em>{{ account.active }} / {{ risk.max_open }} 笔</em></div>
            <div><small>今日已结算净盈亏</small>
              <em :class="tone(risk.day_pnl)">{{ usd(risk.day_pnl) }}</em></div>
          </div>
          <p v-if="risk.block" class="sub down">{{ risk.block }}。原仓位继续结算。</p>
          <p class="sub">
            当日净亏损达 {{ usd(risk.daily_stop) }} 或累计净亏损达 {{ usd(risk.total_stop) }} 时停止开仓。
            已有仓位仍可能产生损失。模拟成交在开仓时扣除现金，结算后才更新权益。
          </p>
        </section>
        <div class="tiles">
          <article>
            <small>本轮已读目录</small
            ><strong>{{ fmt(data.cycle.processed || 0, 0) }}</strong>
            <p>已完成 {{ data.cycle.rounds || 0 }} 轮全目录遍历</p>
          </article>
          <article>
            <small>累计行情检查</small
            ><strong>{{ fmt(data.stats.checks || 0, 0) }}</strong>
            <p>{{ fmt(data.stats.quoted || 0, 0) }} 次具备双边报价</p>
          </article>
          <article>
            <small>今日模拟成交</small
            ><strong
              >{{
                account.days[0]?.day === account.today
                  ? account.days[0].opened
                  : 0
              }}
              <small>笔</small></strong
            >
            <p>当前 {{ account.active }} 笔等待结算</p>
          </article>
          <article>
            <small>已结算最大回撤</small
            ><strong>{{ pct(account.drawdown, 2) }}</strong>
            <p>未计未平仓浮动损益</p>
          </article>
        </div>
        <Studies :labs="data.labs || {}" :now="data.now" :page="page" />
      </template>
      <div :class="{ columns: page === 0 }" v-if="page <= 1">
        <section class="panel">
          <div class="head">
            <h2>盘口价差</h2>
            <div class="tabs">
              <button
                v-for="p in ['同市场合并', '互斥事件']"
                @click="pair = p"
                :class="{ selected: pair === p }"
              >
                {{ p }}
              </button>
            </div>
          </div>
          <p class="sub">
            {{
              pair === "同市场合并"
                ? "同市场按 5、10、20 份比较扣费后净收益，两侧等量。"
                : "互斥事件按两侧各 20 份 No 估算，只观察。"
            }}
            仅列近 5 分钟报价。
          </p>
          <div class="grid">
            <table>
              <thead>
                <tr>
                  <th>预测市场</th>
                  <th>组合成本 / 份</th>
                  <th>净价差 / 份</th>
                  <th>初筛</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="m in markets" :key="m.key">
                  <td>
                    <a
                      :href="link(m.legs[0].slug)"
                      target="_blank"
                      rel="noopener noreferrer"
                      >{{ m.legs[0].title }}<Icon name="external"
                    /></a>
                    <small v-if="pair === '互斥事件'">{{
                      m.legs[1].title
                    }}</small><small
                      >{{ time(m.at) }} · {{ m.qty }} 份 ·
                      {{
                        m.legs
                          .map((l) => l.side + " " + cents(l.price))
                          .join(" + ")
                      }}</small
                    >
                  </td>
                  <td>{{ cents(m.cost / m.qty) }}</td>
                  <td :class="tone(m.edge)">{{ cents(m.edge) }}</td>
                  <td>
                    <span class="badge" :class="{ yes: m.eligible && pair === '同市场合并' }">{{
                      pair === "互斥事件" ? "仅观察" : m.eligible ? "通过" : "不足"
                    }}</span>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
          <div v-if="!markets.length" class="empty">
            近 5 分钟暂无满足条件的{{ pair }}报价
          </div>
          <button v-if="page === 0" class="more" @click="go(1)">
            查看扫描明细 <Icon name="arrow" />
          </button>
          <p class="sub bottom" v-else>
            两边成本均计入吃单费及每份 0.1¢ 成本缓冲。初筛净价差至少
            0.5¢，同市场合并须二次核价。互斥事件只观察，未模拟单腿成交风险。
          </p>
        </section>
        <aside v-if="page === 0">
          <section class="panel">
            <div class="head">
              <h2>策略表现</h2>
              <button class="plain" aria-label="打开模拟账本" @click="go(4)">
                <Icon name="arrow" />
              </button>
            </div>
            <div
              class="item"
              v-for="(r, i) in account.strategies"
              :key="r.name"
            >
              <div class="symbol" :class="'s' + i">
                <Icon :name="['套利扫描', '钱包追踪', '概率模型'][i]" />
              </div>
              <div>
                <h3>{{ r.name }}</h3>
                <small
                  >已结算 {{ r.closed }} 笔 · 胜率
                  {{ pct(r.closed ? r.wins / r.closed : null) }}</small
                >
              </div>
              <em>{{ usd(r.pnl) }}</em>
            </div>
          </section>
          <section class="panel">
            <div class="head">
              <h2>模型验证</h2>
              <button class="plain" aria-label="打开模型" @click="go(2)">
                <Icon name="arrow" />
              </button>
            </div>
            <div class="item" v-for="(v, k) in data.models" :key="k">
              <div>
                <h3>{{ k }}市场</h3>
                <small
                  >{{ v.samples || 0 }} 个样本 · 验证
                  {{ v.test || 0 }} 个 · 滚动胜出 {{ v.fold_wins ?? "—" }}/3</small
                >
              </div>
              <em class="badge" :class="{ yes: v.ready }">{{
                v.status || "待训练"
              }}</em>
            </div>
          </section>
        </aside>
      </div>
      <section class="panel" v-if="page === 1">
        <div class="head">
          <h2>扫描记录</h2>
          <small>按批次轮询 · 次数含重复市场</small>
        </div>
        <div class="grid">
          <table>
            <thead>
              <tr>
                <th>时间</th>
                <th>范围</th>
                <th>检查市场</th>
                <th>订单簿</th>
                <th>双边有效</th>
                <th>初筛通过</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="h in data.history.slice(0, 20)">
                <td>{{ time(h.at) }}</td>
                <td>{{ h.source }}</td>
                <td>{{ h.markets }}</td>
                <td>{{ h.books }}</td>
                <td>{{ h.quoted }}</td>
                <td>{{ h.eligible }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>
      <template v-if="page === 2">
        <div class="twocol">
          <section class="panel" v-for="(v, g) in data.models" :key="g">
            <div class="head">
              <h2>{{ g }} · 概率校准</h2>
              <span class="badge" :class="{ yes: v.ready }">{{
                v.status || "待训练"
              }}</span>
            </div>
            <div class="metrics light">
              <div>
                <small>历史样本</small><em>{{ v.samples || 0 }}</em>
              </div>
              <div>
                <small>训练</small><em>{{ v.train || 0 }}</em>
              </div>
              <div>
                <small>验证</small><em>{{ v.test || 0 }}</em>
              </div>
            </div>
            <div class="metrics light">
              <div>
                <small>模型 Brier</small><em>{{ fmt(v.brier, 4) }}</em>
              </div>
              <div>
                <small>市场 Brier</small><em>{{ fmt(v.base, 4) }}</em>
              </div>
              <div>
                <small>更新时间</small><em>{{ time(v.updated) }}</em>
              </div>
            </div>
          </section>
        </div>
        <section class="panel">
          <div class="head">
            <h2>概率偏差</h2>
            <div class="tabs">
              <button
                v-for="s in ['天气', '经济']"
                @click="subject = s"
                :class="{ selected: s === subject }"
              >
                {{ s }}
              </button>
            </div>
          </div>
          <p class="sub">
            滚动验证胜出 {{ data.models[subject]?.fold_wins ?? "—" }}/3 期。Brier 越低，历史概率误差越小。
            距截止 20 至 28 小时、预期净价差至少 5¢ 的信号经二次核价后，每个事件只跟踪一次。
            验证期只观察，通过前瞻验证才允许模拟开仓。下表含仅观察记录，账户盈亏只按账本成交计算。
          </p>
          <div class="grid">
            <table>
              <thead>
                <tr><th>方向</th><th>验证事件</th><th>待验证</th><th>预测兑付率</th><th>实际兑付率</th><th>扣费后盈亏</th><th>验证状态</th></tr>
              </thead>
              <tbody>
                <tr v-for="side in ['Yes','No']" :key="side">
                  <td>{{ subject }} · {{ side }}</td>
                  <td>{{ trials[side]?.count || 0 }} 笔 / {{ trials[side]?.days || 0 }} 天</td>
                  <td>{{ trials[side]?.waiting || 0 }} 笔</td>
                  <td>{{ pct(trials[side]?.forecast) }}</td>
                  <td>{{ pct(trials[side]?.actual) }}</td>
                  <td :class="tone(trials[side]?.pnl)">{{ usd(trials[side]?.pnl) }}</td>
                  <td>{{ trials[side]?.reason || "等待信号" }}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <p class="sub bottom">
            正式通过验证需至少 60 个独立事件、覆盖 14 个开仓日，并通过扣费收益和波动检查。
            方向交易可用额度 {{ usd(account.direction_budget) }}。{{ time(focus.at) }} 更新。
          </p>
          <div class="grid">
            <table>
              <thead>
                <tr>
                  <th>预测市场</th>
                  <th>市场 Yes</th>
                  <th>原模型 Yes</th><th>校正后 Yes</th>
                  <th>较优方向</th>
                  <th>预期净价差</th>
                  <th>状态</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="r in focus.projections">
                  <td>
                    <a :href="link(r.slug)" target="_blank" rel="noopener">{{
                      r.title
                    }}</a
                    ><small>截止 {{ date(r.end) }}</small>
                  </td>
                  <td>{{ pct(r.midpoint) }}</td>
                  <td>{{ pct(r.raw_probability) }}</td><td>{{ pct(r.probability) }}</td>
                  <td>{{ r.side || "—" }}</td>
                  <td>{{ cents(r.edge) }}</td>
                  <td>{{ r.status }}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <div class="empty" v-if="!focus.projections?.length">
            本批检查
            {{ focus.markets || 0 }} 个市场，暂无满足深度和时效的双边报价。
          </div>
        </section></template
      >
      <template v-if="page === 3">
        <section class="panel">
          <div class="head">
            <h2>月度盈利榜 · 前 10 名最近成交</h2>
            <small>{{ time(data.wallets.at) }} 更新</small>
          </div>
          <p class="sub">
            点击钱包查看最近成交。榜单按已实现盈亏排序，盈利天数和最大回撤按近一个月持仓损益曲线估算。仅观察，不跟单。缺失
            {{ data.wallets.missing || 0 }} 个钱包。
          </p>
          <div class="grid">
            <table>
              <thead>
                <tr>
                  <th>钱包</th>
                  <th>月度已实现盈亏</th>
                  <th>成交量</th>
                  <th>盈利天数</th>
                  <th>最大回撤额</th>
                </tr>
              </thead>
              <tbody>
                <tr
                  v-for="w in wallets"
                  :class="{ picked: w.address === chosen?.address }"
                  @click="selection = w.address"
                  class="clickable"
                >
                  <td>
                    <button class="plain" @click="selection = w.address">
                      {{ w.rank }}　{{ w.name }}</button
                    ><small
                      >{{ w.address.slice(0, 9) }}…{{
                        w.address.slice(-6)
                      }}</small
                    >
                  </td>
                  <td :class="tone(w.pnl)">{{ usd(w.pnl) }}</td>
                  <td>{{ fmt(w.volume, 0) }}</td>
                  <td>{{ w.positive }} / {{ w.days }}</td>
                  <td>{{ usd(w.drawdown) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <div class="empty" v-if="!wallets.length">等待公开钱包数据</div>
        </section>
        <section class="panel" v-if="chosen">
          <div class="head">
            <h2>{{ chosen.name }} · 最近成交</h2>
          </div>
          <div class="item" v-for="t in chosen.trades">
            <div>
              <h3>{{ t.title }}</h3>
              <small
                >{{ date(t.timestamp) }} · {{ t.side }} {{ t.outcome }}</small
              >
            </div>
            <em>{{ fmt(t.size) }} 份 × {{ cents(t.price) }}</em>
          </div>
          <div class="empty" v-if="!chosen.trades.length">暂无公开成交记录</div>
        </section></template
      >
      <template v-if="page === 4">
        <section class="panel">
          <div class="head">
            <h2>策略对照</h2>
            <small>持仓按成本列示</small>
          </div>
          <p v-if="directional?.closed" class="sub">
            概率偏差已结算 {{ directional.closed }} 笔，盈利合计 {{ usd(directional.profit) }}，亏损合计 {{ usd(directional.loss) }}。
            按份额加权，平均预测兑付率 {{ pct(directional.forecast) }}，实际 {{ pct(directional.actual) }}，覆盖成本需 {{ pct(directional.breakeven) }}。
            未结算金额 {{ usd(account.locked) }} 仍有损失风险。
          </p>
          <div class="grid">
            <table>
              <thead>
                <tr>
                  <th>策略</th>
                  <th>模拟成交</th>
                  <th>已结算</th>
                  <th>盈利率</th>
                  <th>已结算回报率</th>
                  <th>净盈亏</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="r in account.strategies">
                  <td>{{ r.name }}</td>
                  <td>{{ r.opened }}</td>
                  <td>{{ r.closed }}</td>
                  <td>{{ pct(r.closed ? r.wins / r.closed : null) }}</td>
                  <td>{{ pct(r.roi) }}</td>
                  <td>{{ usd(r.pnl) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>
        <section class="panel">
          <div class="head">
            <h2>每日复盘</h2>
            <small>北京时间自然日</small>
          </div>
          <div class="grid">
            <table>
              <thead>
                <tr>
                  <th>日期</th>
                  <th>检查次数</th>
                  <th>复核未成交</th>
                  <th>成交</th>
                  <th>已结算</th>
                  <th>盈利率</th>
                  <th>入场费</th>
                  <th>净盈亏</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="d in account.days">
                  <td>{{ d.day }}</td>
                  <td>{{ fmt(d.scanned, 0) }}</td>
                  <td>{{ d.rejected }}</td>
                  <td>{{ d.opened }}</td>
                  <td>{{ d.closed }}</td>
                  <td>{{ pct(d.closed ? d.wins / d.closed : null) }}</td>
                  <td>{{ usd(d.fees) }}</td>
                  <td>{{ usd(d.pnl) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>
        <section class="panel">
          <div class="head">
            <h2>模拟成交明细</h2>
            <small>最近 100 笔</small>
          </div>
          <div v-for="o in account.orders" class="item">
            <div>
              <h3>{{ o.kind }} · {{ o.qty }} 份
                <span v-if="o.pilot" class="badge">验证期试单</span>
              </h3>
              <small v-for="l in o.legs"
                >{{ l.title }} · {{ l.side }} {{ cents(l.price) }}</small
              ><small
                >{{ date(o.opened) }} · 成本 {{ usd(o.cost) }} · 手续费
                {{ usd(o.fee) }}</small
              >
            </div>
            <em>{{ o.closed ? usd(o.pnl) : "待结算" }}</em>
          </div>
          <div class="empty" v-if="!account.orders.length">
            尚无通过二次核价与风险检查的模拟成交。已记录的观察信号不会补记成交。
          </div>
        </section></template
      >
      <footer>
        Polymarket Quant　/　仅使用公开数据 · 仅模拟交易 · 不连接钱包 ·
        金额以美元估算
      </footer>
    </template>
    <section v-else class="panel empty">正在读取本机研究数据…</section>
    </template>
  </main>
</template>
