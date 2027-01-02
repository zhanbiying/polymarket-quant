-- Offline PostgreSQL rotation. Stop both paper writers and take a verified dump first.
-- Supply a new, unique archive schema via psql -v archive=... . Reusing a name must fail.
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout='8s';
SET LOCAL statement_timeout='45s';
CREATE SCHEMA :"archive";
ALTER TABLE public.snapshots SET SCHEMA :"archive";
ALTER TABLE public.rapid_rounds SET SCHEMA :"archive";
ALTER TABLE public.lab_trades SET SCHEMA :"archive";
ALTER TABLE public.strategy_reports SET SCHEMA :"archive";
-- Optional before the first release with time-window research. The rapid
-- worker will recreate the empty observation table after rotation.
ALTER TABLE IF EXISTS public.rapid_probes SET SCHEMA :"archive";
CREATE TABLE public.snapshots (LIKE :"archive".snapshots INCLUDING ALL);
CREATE TABLE public.rapid_rounds (LIKE :"archive".rapid_rounds INCLUDING ALL);
CREATE TABLE public.lab_trades (LIKE :"archive".lab_trades INCLUDING ALL);
CREATE TABLE public.strategy_reports (LIKE :"archive".strategy_reports INCLUDING ALL);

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
COMMIT;
