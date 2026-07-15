from epd_extractor.cli import main


def test_cli_reports_invalid_path(capsys):
    assert main(["missing.pdf"]) == 2
    assert "PDF file not found" in capsys.readouterr().err

