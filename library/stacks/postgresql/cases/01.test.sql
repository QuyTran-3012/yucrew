-- library-expected: Z0001
INSERT INTO document VALUES (10, 1, 'Document');
INSERT INTO feedback VALUES (1, 1, 10, 'Valid');
DO $$
BEGIN
 BEGIN
  INSERT INTO feedback VALUES (2, 2, 10, 'Invalid');
 EXCEPTION WHEN foreign_key_violation THEN
  RETURN;
 END;
 RAISE EXCEPTION USING ERRCODE = 'Z0001', MESSAGE = 'scope assertion';
END $$;
