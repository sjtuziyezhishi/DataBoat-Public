from report_agent.review.catalog import pack_review_catalog_records, unpack_review_catalog_records


def test_catalog_transport_is_lossless_including_order_types_and_refs():
    from tests.report_agent.test_m1_review_planner import M1ReviewPlannerTests
    catalog=M1ReviewPlannerTests().catalog()
    packed=pack_review_catalog_records(catalog)
    assert unpack_review_catalog_records(packed)==catalog['records']
    assert packed['columns']==['kind','physical_identifier','data_type','is_nullable']
    assert len(packed['rows'])==len(catalog['records'])
