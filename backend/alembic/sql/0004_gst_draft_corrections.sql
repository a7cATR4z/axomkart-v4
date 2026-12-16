
-- ============================================================
-- Revision 0004_gst_draft_corrections: audited draft-only field corrections for the GSTR-1 preview.
-- Posted bills, bill lines, journals and issued documents are never edited: the exporter overlays
-- the latest correction per (bill_line_id, field) at serialization time only.
-- ============================================================
CREATE TABLE gst_draft_corrections (                          -- append-only; a wrong correction is superseded by a newer row
  id INTEGER PRIMARY KEY,
  bill_line_id INTEGER NOT NULL REFERENCES bill_lines(id),
  field_name TEXT NOT NULL CHECK (field_name IN ('hsn', 'uqc_code')),
  old_value TEXT,
  new_value TEXT NOT NULL CHECK (length(trim(new_value)) > 0),
  reason TEXT NOT NULL CHECK (length(trim(reason)) > 0),
  user_id INTEGER NOT NULL REFERENCES users(id),
  at TEXT NOT NULL
);
CREATE TRIGGER gst_draft_corr_eligible BEFORE INSERT ON gst_draft_corrections
WHEN NOT EXISTS (SELECT 1 FROM bill_lines l JOIN bills b ON b.id = l.bill_id AND b.status = 'posted'
                 JOIN bill_gst g ON g.bill_id = b.id
                 WHERE l.id = NEW.bill_line_id)
BEGIN SELECT RAISE(ABORT,'Only a line of a posted GST bill can be draft-corrected'); END;
CREATE TRIGGER gst_draft_corr_filed BEFORE INSERT ON gst_draft_corrections
WHEN EXISTS (
  SELECT 1 FROM gst_filed_periods f
  WHERE f.return_type = 'GSTR-1'
    AND NOT EXISTS (SELECT 1 FROM gst_filed_periods n WHERE n.supersedes_id = f.id)
    AND (EXISTS (SELECT 1 FROM bill_lines l JOIN bills b ON b.id = l.bill_id
                 WHERE l.id = NEW.bill_line_id AND substr(b.bill_at, 1, 10) BETWEEN f.period_start AND f.period_end)
      OR EXISTS (SELECT 1 FROM sales_return_lines rl JOIN sales_returns r ON r.id = rl.return_id AND r.status = 'posted'
                 WHERE rl.bill_line_id = NEW.bill_line_id AND substr(r.return_at, 1, 10) BETWEEN f.period_start AND f.period_end)))
BEGIN SELECT RAISE(ABORT,'The line belongs to a period already recorded as filed'); END;
CREATE TRIGGER gst_draft_corr_no_replace BEFORE INSERT ON gst_draft_corrections
WHEN EXISTS (SELECT 1 FROM gst_draft_corrections WHERE id = NEW.id)
BEGIN SELECT RAISE(ABORT,'Draft corrections are never replaced'); END;
CREATE TRIGGER gst_draft_corr_no_update BEFORE UPDATE ON gst_draft_corrections BEGIN SELECT RAISE(ABORT,'Draft corrections are never edited'); END;
CREATE TRIGGER gst_draft_corr_no_delete BEFORE DELETE ON gst_draft_corrections BEGIN SELECT RAISE(ABORT,'Draft corrections are never deleted'); END;

-- The exporter reads draft-corrected HSN/UQC here: latest correction per field, else the saved sale-time value.
CREATE VIEW gst_draft_line_values AS
SELECT l.id AS bill_line_id,
       COALESCE((SELECT c.new_value FROM gst_draft_corrections c WHERE c.bill_line_id = l.id AND c.field_name = 'hsn' ORDER BY c.id DESC LIMIT 1),
                l.hsn) AS hsn,
       COALESCE((SELECT c.new_value FROM gst_draft_corrections c WHERE c.bill_line_id = l.id AND c.field_name = 'uqc_code' ORDER BY c.id DESC LIMIT 1),
                l.uqc_code) AS uqc_code
FROM bill_lines l;
