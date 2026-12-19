-- Run with an operator account against the isolated, synthetic migration fixture.
SET search_path=archguard,pg_catalog;
SELECT count(*),md5(string_agg(t::text,',' ORDER BY t::text)) FROM review t;
SELECT count(*),md5(string_agg(t::text,',' ORDER BY t::text)) FROM review_output t;
SELECT count(*),md5(string_agg(t::text,',' ORDER BY t::text)) FROM projection t;
SELECT count(*),md5(string_agg(t::text,',' ORDER BY t::text)) FROM active_evidence t;
SELECT count(*),md5(string_agg(t::text,',' ORDER BY t::text)) FROM membership t;
