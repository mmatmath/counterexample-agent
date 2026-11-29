import subprocess
from unittest.mock import patch

import pytest

from hb.tasks import read_text


def test_missing_pdftotext_reports_dependency_and_path(tmp_path, monkeypatch):
    pdf = tmp_path / "statement.pdf"
    pdf.write_bytes(b"%PDF")
    monkeypatch.setenv("PATH", "")
    with pytest.raises(ValueError, match="pdftotext is missing") as err:
        read_text(pdf)
    assert str(pdf) in str(err.value)
    assert "poppler-utils" in str(err.value)


@pytest.mark.parametrize(("status", "output", "error", "message"), [
    (1, b"partial extraction", b"Syntax Error", "Syntax Error"),
    (0, b"\n\f", b"", "no readable text"),
])
def test_broken_pdf_reports_converter_failure(tmp_path, status, output, error, message):
    pdf = tmp_path / "statement.pdf"
    result = subprocess.CompletedProcess([], status, stdout=output, stderr=error)
    with patch("hb.tasks.subprocess.run", return_value=result), pytest.raises(ValueError, match=message):
        read_text(pdf)


@pytest.mark.parametrize("suffix", [".md", ".txt"])
def test_unavailable_pdf_uses_same_name_text_copy(tmp_path, monkeypatch, capsys, suffix):
    pdf = tmp_path / "statement.pdf"
    pdf.write_bytes(b"%PDF")
    (tmp_path / "README.md").write_text("Unrelated instructions")
    alternate = pdf.with_suffix(suffix)
    alternate.write_text("Find the minimum")
    monkeypatch.setenv("PATH", "")
    assert read_text(pdf) == "Find the minimum"
    assert str(alternate) in capsys.readouterr().err
