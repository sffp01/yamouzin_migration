-- =====================================================================
-- v_supplier : Supplier 이관용 스테이징 뷰
-- 소스: office.client (1) + office.settleday (0..1, CLIENT 기준 1:1)
-- 매핑: mapping/Supplier.yaml 의 source 컬럼명과 일치시킴
-- 접속 문자셋: euckr (소스 테이블 charset). 클라이언트에서 charset=euckr 또는 cp949 지정
-- =====================================================================
CREATE OR REPLACE VIEW v_supplier AS
SELECT
  CONCAT('SUP|', c.CLIENT)              AS src_key,                 -- 전역 유일 키 (ID Map / source_doc_no)
  TRIM(c.NAME)                          AS supplier_name,           -- 앞뒤 공백 제거 (6건 확인됨)
  NULLIF(TRIM(c.JOB_CODE), '')          AS tax_id,                  -- 실제 내용은 사업자등록번호(###-##-#####), 공란은 NULL
  NULLIF(TRIM(s.JIGUP_MONTH), '')       AS payment_terms_template,  -- 지급(JIGUP) 기준. 코드값→템플릿명 변환은 매핑 value_map에서
  s.JIGUP_DAYFROM                       AS jigup_dayfrom,           -- 검증용 (비표준 마감일 점검)
  s.JIGUP_DAYTO                         AS jigup_dayto,             -- 검증용
  c.GUBUN                               AS gubun                    -- 거래처 구분. 의미 확정 후 WHERE 필터에 사용
FROM office.client c
LEFT JOIN office.settleday s ON s.CLIENT = c.CLIENT
-- WHERE c.GUBUN IN (...)    -- 매입처로 이관할 구분 코드 확정 후 활성화
;

-- =====================================================================
-- 적재 전 검증 쿼리 (결과가 0건이어야 정상, 아니면 정책 결정)
-- =====================================================================

-- (1) 거래처명 중복 (네이밍이 이름 기준이면 오류, 채번+ID Map이면 허용 가능)
SELECT supplier_name, COUNT(*) AS cnt, GROUP_CONCAT(src_key) AS src_keys
FROM v_supplier GROUP BY supplier_name HAVING COUNT(*) > 1;

-- (2) 사업자번호 중복 (공란 제외)
SELECT tax_id, COUNT(*) AS cnt, GROUP_CONCAT(src_key) AS src_keys
FROM v_supplier WHERE tax_id IS NOT NULL GROUP BY tax_id HAVING COUNT(*) > 1;

-- (3) value_map에 없는 결제조건 코드 (매핑 코드: 당월, 익월, 익익월, 현금)
SELECT payment_terms_template, COUNT(*) AS cnt
FROM v_supplier
WHERE payment_terms_template IS NOT NULL
  AND payment_terms_template NOT IN ('당월','익월','익익월','현금')
GROUP BY payment_terms_template;

-- (4) 비표준 마감일 (말일 31/31 이외). 월 코드만으로는 표현 안 되는 예외
SELECT src_key, payment_terms_template, jigup_dayfrom, jigup_dayto
FROM v_supplier
WHERE payment_terms_template IS NOT NULL
  AND NOT (jigup_dayfrom = 31 AND jigup_dayto = 31);

-- (5) 필수 정보 점검: 이름 공란
SELECT src_key FROM v_supplier WHERE supplier_name = '';

-- (6) 현황 집계 (대사 기준선)
SELECT gubun, COUNT(*) AS cnt,
       SUM(tax_id IS NULL)                 AS no_tax_id,
       SUM(payment_terms_template IS NULL) AS no_terms
FROM v_supplier GROUP BY gubun ORDER BY gubun;