\copy (SELECT * FROM cmi_reports ORDER BY row_no) TO 'C:/Users/aman.kumar/Desktop/CMI/runall/raw_f1.csv' CSV HEADER
\copy (SELECT * FROM cmi_reportsummery ORDER BY row_no) TO 'C:/Users/aman.kumar/Desktop/CMI/runall/raw_f2.csv' CSV HEADER
\copy (SELECT * FROM (SELECT DISTINCT ON (rid) * FROM cmi_report_dynamic ORDER BY rid, row_no) d ORDER BY row_no) TO 'C:/Users/aman.kumar/Desktop/CMI/runall/raw_f3.csv' CSV HEADER
