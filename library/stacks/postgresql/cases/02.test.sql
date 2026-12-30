-- library-expected: Z0001
INSERT INTO team VALUES (1, 'A'), (2, 'B'), (3, 'C');
INSERT INTO ticket VALUES (10, 1, 'open'), (11, 2, 'closed');
DO $$
BEGIN
 IF (SELECT count(*) FROM team_open) <> 3 OR
    NOT EXISTS (SELECT 1 FROM team_open WHERE id = 1 AND open_count = 1) OR
    NOT EXISTS (SELECT 1 FROM team_open WHERE id = 2 AND open_count = 0) OR
    NOT EXISTS (SELECT 1 FROM team_open WHERE id = 3 AND open_count = 0) THEN
  RAISE EXCEPTION USING ERRCODE = 'Z0001', MESSAGE = 'dashboard assertion';
 END IF;
END $$;
