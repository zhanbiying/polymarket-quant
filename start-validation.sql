-- Offline PostgreSQL rotation. Stop both paper writers and take a verified dump first.
-- Supply a new, unique archive schema via psql -v archive=... . Reusing a name must fail.
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout='8s';
SET LOCAL statement_timeout='45s';

-- Permanent learning journal. Rotation moves only the round ledgers below,
-- never these tables. No balance, open position, PnL, loss latch or
-- promotion state is allowed here.
CREATE TABLE IF NOT EXISTS public.learning_rounds(
    slug TEXT PRIMARY KEY, ends BIGINT NOT NULL, minutes INTEGER NOT NULL,
    closed BIGINT NOT NULL, payload TEXT NOT NULL, origin TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS learning_rounds_closed ON public.learning_rounds(closed);
CREATE TABLE IF NOT EXISTS public.learning_probes(
    strategy TEXT NOT NULL, slug TEXT NOT NULL, phase INTEGER NOT NULL,
    opened BIGINT NOT NULL, market_id TEXT NOT NULL, condition_id TEXT NOT NULL,
    token TEXT NOT NULL, side TEXT NOT NULL, regime TEXT NOT NULL,
    raw DOUBLE PRECISION NOT NULL, candidate DOUBLE PRECISION NOT NULL,
    cost DOUBLE PRECISION NOT NULL, qty INTEGER NOT NULL, origin TEXT NOT NULL,
    PRIMARY KEY(strategy,slug,phase));
CREATE INDEX IF NOT EXISTS learning_probes_time ON public.learning_probes(opened);
CREATE TABLE IF NOT EXISTS public.learning_fills(
    strategy TEXT NOT NULL, slug TEXT NOT NULL, opened BIGINT NOT NULL,
    closed BIGINT NOT NULL, market_id TEXT NOT NULL, condition_id TEXT NOT NULL,
    token TEXT NOT NULL, side TEXT NOT NULL, raw DOUBLE PRECISION NOT NULL,
    qty INTEGER NOT NULL, cost DOUBLE PRECISION NOT NULL,
    has_decision INTEGER NOT NULL, origin TEXT NOT NULL,
    PRIMARY KEY(strategy,slug,opened));
CREATE INDEX IF NOT EXISTS learning_fills_time ON public.learning_fills(opened,closed);

CREATE SCHEMA :"archive";
ALTER TABLE public.snapshots SET SCHEMA :"archive";
ALTER TABLE public.rapid_rounds SET SCHEMA :"archive";
ALTER TABLE public.lab_trades SET SCHEMA :"archive";
ALTER TABLE public.strategy_reports SET SCHEMA :"archive";
ALTER TABLE IF EXISTS public.rapid_probes SET SCHEMA :"archive";
CREATE TABLE public.snapshots (LIKE :"archive".snapshots INCLUDING ALL);
CREATE TABLE public.rapid_rounds (LIKE :"archive".rapid_rounds INCLUDING ALL);
CREATE TABLE public.lab_trades (LIKE :"archive".lab_trades INCLUDING ALL);
CREATE TABLE public.strategy_reports (LIKE :"archive".strategy_reports INCLUDING ALL);
CREATE TABLE IF NOT EXISTS public.rapid_probes(
    strategy TEXT NOT NULL, slug TEXT NOT NULL, phase INTEGER NOT NULL,
    opened BIGINT NOT NULL, market_id TEXT NOT NULL, condition_id TEXT NOT NULL,
    token TEXT NOT NULL, side TEXT NOT NULL, regime TEXT NOT NULL,
    raw DOUBLE PRECISION NOT NULL, candidate DOUBLE PRECISION NOT NULL,
    cost DOUBLE PRECISION NOT NULL, qty INTEGER NOT NULL,
    PRIMARY KEY(strategy,slug,phase));
CREATE INDEX IF NOT EXISTS probe_time ON public.rapid_probes(opened);

-- Carry forward only resolved binary labels, point-in-time probes and settled
-- trial observations into the permanent learning journal.
INSERT INTO public.learning_rounds(slug,ends,minutes,closed,payload,origin)
SELECT slug,ends,minutes,closed,
       jsonb_build_object(
           'slug',slug,'end',ends,'closed',closed,'minutes',minutes,
           'coin',payload::jsonb->>'coin',
           'label',(payload::jsonb->>'label')::double precision,
           'id',payload::jsonb->>'id',
           'condition',payload::jsonb->>'condition',
           'tokens',payload::jsonb->'tokens')::text,
       :'archive'
FROM :"archive".rapid_rounds
WHERE closed IS NOT NULL
  AND (payload::jsonb->>'label')::double precision IN (0,1)
  AND payload::jsonb ?& array['end','coin','label','id','condition','tokens']
ON CONFLICT(slug) DO NOTHING;

INSERT INTO public.learning_fills(
    strategy,slug,opened,closed,market_id,condition_id,token,side,raw,qty,cost,has_decision,origin)
SELECT strategy,identity,opened,closed,
       details::jsonb->>'id',details::jsonb->>'condition',details::jsonb->>'token',
       details::jsonb->>'side',
       coalesce((details::jsonb->'decision'->>'raw')::double precision,
                (details::jsonb->>'prob')::double precision),
       (details::jsonb->>'qty')::integer,cost,
       CASE WHEN details::jsonb ? 'decision' THEN 1 ELSE 0 END,
       :'archive'
FROM :"archive".lab_trades
WHERE closed IS NOT NULL AND substr(strategy,1,6)='trial_'
  AND (details::jsonb ? 'prob' OR details::jsonb ? 'decision')
ON CONFLICT(strategy,slug,opened) DO NOTHING;

SELECT to_regclass(:'archive' || '.rapid_probes') IS NOT NULL AS has_probes \gset
\if :has_probes
INSERT INTO public.learning_probes(
    strategy,slug,phase,opened,market_id,condition_id,token,side,regime,raw,candidate,cost,qty,origin)
SELECT strategy,slug,phase,opened,market_id,condition_id,token,side,regime,
       raw,candidate,cost,qty,:'archive'
FROM :"archive".rapid_probes
ON CONFLICT(strategy,slug,phase) DO NOTHING;
\endif

-- Keep only offline research. No order, live forecast, signal, loss latch or promotion survives.
INSERT INTO public.snapshots(name,payload)
SELECT name,payload FROM :"archive".snapshots
WHERE name IN ('training:84','training:100328','training:wx-history');

-- Keep compact features and known labels for fitting, outside the new validation journal.
WITH examples AS (
    SELECT minutes, payload::jsonb AS x FROM :"archive".rapid_rounds
    WHERE closed IS NOT NULL AND minutes IN (5,15)
    UNION ALL
    SELECT split_part(name,':',3)::integer, jsonb_array_elements(payload::jsonb)
    FROM :"archive".snapshots WHERE name IN ('training:rapid:5','training:rapid:15')
), recent AS (
    SELECT minutes,x,row_number() OVER (PARTITION BY minutes ORDER BY (x->>'closed')::bigint DESC) AS seq
    FROM examples WHERE x ?& array['at','end','closed','x','label']
)
INSERT INTO public.snapshots(name,payload)
SELECT 'training:rapid:' || minutes,
       jsonb_agg(jsonb_build_object('at',x->'at','end',x->'end','closed',x->'closed',
                                   'x',x->'x','label',x->'label') ORDER BY seq)::text
FROM recent WHERE seq<=3000 GROUP BY minutes;

INSERT INTO public.snapshots(name,payload) VALUES
('validation', jsonb_build_object('started',floor(extract(epoch from clock_timestamp()))::bigint)::text),
('paused','true');

SELECT name, length(payload) FROM public.snapshots ORDER BY name;
SELECT strategy,count(*) AS archived,count(*) FILTER (WHERE closed IS NULL) AS frozen
  FROM :"archive".lab_trades GROUP BY strategy;
SELECT 'learning_rounds' AS table,count(*) FROM public.learning_rounds
UNION ALL SELECT 'learning_probes',count(*) FROM public.learning_probes
UNION ALL SELECT 'learning_fills',count(*) FROM public.learning_fills;
COMMIT;
