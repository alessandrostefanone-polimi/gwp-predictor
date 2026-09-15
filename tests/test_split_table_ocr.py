from epd_extractor.split_table_ocr import _cluster_columns, _product_labels


def test_clusters_split_table_product_columns_and_keeps_headers():
    points = [
        (315.0, 50.0, "PERFORMANCE AMBIENTALI - DETTAGLIO PRODOTTI"),
        (315.0, 250.0, "CEM I 52,5 R"),
        (438.0, 250.0, "CEM II/A-LL 42,5 R"),
        *((315.0, y, value) for y, value in ((430, "986,76"), (480, "1,70"), (530, "0,50"))),
        *((438.0, y, value) for y, value in ((430, "829,60"), (480, "1,44"), (530, "0,42"))),
    ]

    columns = _cluster_columns(points)
    products = _product_labels(points, columns)

    assert columns == [315.0, 438.0]
    assert products == ["CEM I 52,5 R", "CEM II/A-LL 42,5 R"]
