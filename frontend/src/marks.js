export function fresh(b, now) {
  return b && !b.error && now >= b.atQuotes && now - b.atQuotes <= 15;
}

export function marked(b, key, count, cost, now) {
  if (count === 0) return 0;
  const row = b?.rows?.[key];
  return fresh(b, now) && row?.pending === count && Math.abs(row.locked - cost) < 1e-5
    ? row.floating
    : null;
}
