CREATE TABLE sample (id bigint PRIMARY KEY, lease_owner text, lease_until timestamptz, done boolean NOT NULL DEFAULT false);
INSERT INTO sample(id) VALUES (1);
-- library-template
DO $$
DECLARE n bigint;
BEGIN
 SELECT sample_claim('worker-a') INTO n;
 IF n <> 1 THEN RAISE EXCEPTION 'assert_claim'; END IF;
 IF sample_claim('worker-b') IS NOT NULL THEN RAISE EXCEPTION 'assert_active_lease'; END IF;
 IF sample_finish(1,'worker-b') THEN RAISE EXCEPTION USING ERRCODE = 'Z0003', MESSAGE = 'assert_wrong_owner'; END IF;
 UPDATE sample SET lease_until = clock_timestamp() - interval '1 second' WHERE id=1;
 IF sample_finish(1,'worker-a') THEN RAISE EXCEPTION 'assert_expired_finish'; END IF;
 SELECT sample_claim('worker-b') INTO n;
 IF n <> 1 OR NOT sample_finish(1,'worker-b') THEN RAISE EXCEPTION 'assert_reclaim'; END IF;
 IF sample_finish(1,'worker-b') OR sample_claim('worker-a') IS NOT NULL THEN RAISE EXCEPTION 'assert_second_run'; END IF;
END $$;
-- Hai phiên đồng thời cần test riêng; một phiên không chứng minh SKIP LOCKED.
