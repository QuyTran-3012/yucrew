-- library-expected: Z0001
INSERT INTO inventory VALUES (1, 10);
DO $$
DECLARE a integer; b integer; first_result integer; second_result integer;
BEGIN
 SELECT stock INTO a FROM inventory WHERE id = 1;
 SELECT stock INTO b FROM inventory WHERE id = 1;
 first_result := reserve_item(1, a);
 second_result := reserve_item(1, b);
 IF first_result IS NULL OR second_result IS NULL OR
    (SELECT stock FROM inventory WHERE id = 1) <> 8 THEN
  RAISE EXCEPTION USING ERRCODE = 'Z0001', MESSAGE = 'stock assertion';
 END IF;
 UPDATE inventory SET stock = 1 WHERE id = 1;
 first_result := reserve_item(1, 1);
 second_result := reserve_item(1, 1);
 IF first_result IS NULL OR second_result IS NOT NULL OR
    (SELECT stock FROM inventory WHERE id = 1) <> 0 THEN
  RAISE EXCEPTION USING ERRCODE = 'Z0001', MESSAGE = 'guard assertion';
 END IF;
END $$;
