CREATE TABLE sample_parent (tenant_id bigint NOT NULL, id bigint NOT NULL, PRIMARY KEY (tenant_id,id), UNIQUE (tenant_id));
INSERT INTO sample_parent VALUES (1,10),(2,20);
-- library-template
INSERT INTO sample VALUES (1,1,10,'ok');
DO $$
DECLARE c text;
BEGIN
 BEGIN
  INSERT INTO sample VALUES (2,2,10,'ok');
  RAISE EXCEPTION USING ERRCODE = 'Z0001', MESSAGE = 'assert_tenant_fk';
 EXCEPTION WHEN foreign_key_violation THEN
  GET STACKED DIAGNOSTICS c = CONSTRAINT_NAME;
  IF c <> 'sample_parent_fk' THEN RAISE EXCEPTION 'assert_fk_name'; END IF;
 END;
 BEGIN
  INSERT INTO sample VALUES (3,1,10,NULL);
  RAISE EXCEPTION 'assert_required';
 EXCEPTION WHEN check_violation THEN
  GET STACKED DIAGNOSTICS c = CONSTRAINT_NAME;
  IF c <> 'sample_{{field}}_check' THEN RAISE EXCEPTION 'assert_check_name'; END IF;
 END;
END $$;
