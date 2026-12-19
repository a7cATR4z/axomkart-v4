-- ============================================================
-- Revision 0007_gst_seller_snapshot_category: seller snapshot and supply category on new GST bills.
-- Additive only. Existing bill_gst rows keep NULL in these columns (no backfill from the current profile).
-- New GST bills save the legal shop name, optional trade/display name, shop address and supply_category.
-- ============================================================
ALTER TABLE bill_gst ADD COLUMN shop_name TEXT;
ALTER TABLE bill_gst ADD COLUMN shop_trade_name TEXT;
ALTER TABLE bill_gst ADD COLUMN shop_address TEXT;
ALTER TABLE bill_gst ADD COLUMN supply_category TEXT CHECK (supply_category IS NULL OR supply_category = 'regular_domestic');
