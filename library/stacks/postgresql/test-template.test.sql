-- Thay tên bảng và dữ liệu theo nghiệp vụ cần kiểm thử.
CREATE TABLE inventory (
  id integer PRIMARY KEY,
  stock integer NOT NULL CHECK (stock >= 0)
);
INSERT INTO inventory VALUES (1, 10);

-- Một lần mua hợp lệ phải thành công.
UPDATE inventory SET stock = stock - 1
WHERE id = 1 AND stock > 0;

-- Mô phỏng hai client trong một phiên: cả hai đọc trước,
-- rồi cả hai ghi sau; đây không phải thử nghiệm đồng thời thật.
CREATE TEMP TABLE client_reads (client_id integer PRIMARY KEY, stock integer);
INSERT INTO client_reads SELECT 1, stock FROM inventory WHERE id = 1;
INSERT INTO client_reads SELECT 2, stock FROM inventory WHERE id = 1;

-- Thay thao tác này bằng đường ghi nguyên tử của ứng dụng.
UPDATE inventory SET stock = stock - 1
WHERE id = 1 AND stock > 0;
UPDATE inventory SET stock = stock - 1
WHERE id = 1 AND stock > 0;

-- Kiểm cả hai client đã đọc cùng một trạng thái trước khi ghi.
DO $$
BEGIN
  IF (SELECT count(*) FROM client_reads WHERE stock = 9) <> 2 THEN
    RAISE EXCEPTION 'assert_client_reads';
  END IF;
END
$$;

-- Thay giá trị mong đợi theo kết quả cuối của nghiệp vụ.
DO $$
BEGIN
  IF (SELECT count(*) FROM inventory WHERE id = 1 AND stock = 7) <> 1
     OR (SELECT count(*) FROM inventory) <> 1 THEN
    RAISE EXCEPTION 'assert_final_stock';
  END IF;
END
$$;
