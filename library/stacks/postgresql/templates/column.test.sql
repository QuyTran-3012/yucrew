CREATE TABLE sample (id bigint PRIMARY KEY);
INSERT INTO sample SELECT generate_series(1,1001);
-- library-template
DO $$
DECLARE c text;
BEGIN
 IF EXISTS (SELECT FROM sample WHERE {{column}} IS NULL) THEN RAISE EXCEPTION 'assert_backfill'; END IF;
 BEGIN
  INSERT INTO sample(id,{{column}}) VALUES (2000,NULL);
  RAISE EXCEPTION 'assert_required';
 EXCEPTION WHEN not_null_violation THEN
  GET STACKED DIAGNOSTICS c = COLUMN_NAME;
  IF c <> '{{column}}' THEN RAISE EXCEPTION 'assert_column_name'; END IF;
 END;
 IF NOT (SELECT convalidated FROM pg_constraint WHERE conname='sample_{{column}}_check') THEN
  RAISE EXCEPTION USING ERRCODE = 'Z0002', MESSAGE = 'assert_validated';
 END IF;
END $$;
