-- library-expected: Z0001
INSERT INTO intake VALUES (1, 'A', 2, current_date);
DO $$
BEGIN
 BEGIN
  INSERT INTO intake VALUES (2, 'B', 0, current_date);
  RAISE EXCEPTION USING ERRCODE = 'Z0002', MESSAGE = 'zero accepted';
 EXCEPTION WHEN check_violation THEN NULL;
 END;
 BEGIN
  INSERT INTO intake VALUES (4, 'D', -1, current_date);
  RAISE EXCEPTION USING ERRCODE = 'Z0002', MESSAGE = 'negative accepted';
 EXCEPTION WHEN check_violation THEN NULL;
 END;
 BEGIN
  INSERT INTO intake VALUES (3, 'C', NULL, current_date);
 EXCEPTION WHEN not_null_violation THEN RETURN;
 END;
 RAISE EXCEPTION USING ERRCODE = 'Z0001', MESSAGE = 'quantity assertion';
END $$;
