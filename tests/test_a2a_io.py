"""I/O của agent A2A: URL ký sẵn, giải nén phòng thủ (hợp đồng 1.10.0), phong bì."""

import io
import stat
import tarfile
import zipfile
from datetime import UTC, datetime, timedelta

import pytest

from skillops.a2a.envelope import DirectKey, generate_keypair
from skillops.a2a.errors import AgentError
from skillops.a2a.io import GitRepoFetcher, PresignedObjectIO, SafeExtractor
from skillops.a2a.testing import FakePlatform


@pytest.fixture
def s3():
    """Nền tảng giả (URL ký sẵn), tắt sau test."""
    platform = FakePlatform()
    yield platform
    platform.close()


def zip_bytes(entries) -> bytes:
    """Tạo zip từ [(tên, dữ liệu, mode | None, cờ)].

    writestr xoá flag_bits, nên cờ (vd 0x1 = mã hoá) được vá thẳng vào local header
    (offset 6) và thư mục trung tâm (offset 8) của mọi mục.
    """
    buf = io.BytesIO()
    flags = 0
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data, mode, flag in entries:
            info = zipfile.ZipInfo(name)
            if mode is not None:
                info.external_attr = mode << 16
            zf.writestr(info, data)
            flags |= flag
    raw = bytearray(buf.getvalue())
    for sig, offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        start = raw.find(sig)
        while flags and start != -1:
            raw[start + offset] |= flags
            start = raw.find(sig, start + 4)
    return bytes(raw)


def tar_bytes(entries) -> bytes:
    """Tạo tar.gz từ [(tên, dữ liệu | None, loại)]; loại SYMTYPE thì dữ liệu là đích."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data, kind in entries:
            info = tarfile.TarInfo(name)
            info.type = kind
            if kind == tarfile.SYMTYPE:
                info.linkname = data
                tf.addfile(info)
            else:
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def code_of(exc_info) -> str:
    """messageCode của AgentError."""
    return exc_info.value.message_code


# ---------- URL ký sẵn ----------
def test_download_checks_sha_and_size(s3, tmp_path):
    """Tải đúng; lệch sha256 hoặc vượt cỡ: INPUT-002; 404: INPUT-003 thử lại được."""
    objects = PresignedObjectIO(timeout=5)
    ref = s3.put_object("a", b"noi dung")
    assert objects.download(ref, tmp_path / "a", 100).read_bytes() == b"noi dung"
    with pytest.raises(AgentError) as e:
        objects.download({**ref, "sha256": "0" * 64}, tmp_path / "b", 100)
    assert code_of(e) == "INPUT-002"
    with pytest.raises(AgentError) as e:
        objects.download(ref, tmp_path / "c", 3)
    assert code_of(e) == "INPUT-002"
    with pytest.raises(AgentError) as e:
        objects.get({"url": s3.slot("khong-co"), "sha256": ""})
    assert code_of(e) == "INPUT-003" and e.value.retryable


def test_put_writes_slot(s3):
    """PUT ghi đúng byte lên URL ký sẵn."""
    PresignedObjectIO(timeout=5).put(s3.slot("result"), b'{"ok":1}', "application/json")
    assert s3.read("result") == b'{"ok":1}'


# ---------- giải nén phòng thủ ----------
def test_zip_ok(tmp_path):
    """Zip hợp lệ: giải đủ tệp, kể cả thư mục con."""
    archive = tmp_path / "a.zip"
    archive.write_bytes(
        zip_bytes([("src/a.py", b"x=1", None, 0), ("b.md", b"#", None, 0)])
    )
    assert SafeExtractor().extract_zip(archive, tmp_path / "out") == 2
    assert (tmp_path / "out" / "src" / "a.py").read_bytes() == b"x=1"


@pytest.mark.parametrize(
    "entries",
    [
        [("../thoat.py", b"x", None, 0)],
        [("/tuyet-doi.py", b"x", None, 0)],
        [("C:/o-dia.py", b"x", None, 0)],
        [("a\\b.py", b"x", None, 0)],
        [("A.py", b"x", None, 0), ("a.py", b"y", None, 0)],
        [("bi-mat.py", b"x", None, 0x1)],
        [("lien-ket", b"/etc/passwd", stat.S_IFLNK | 0o777, 0)],
    ],
    ids=[
        "dotdot",
        "absolute",
        "drive",
        "backslash",
        "dup-case",
        "encrypted",
        "symlink",
    ],
)
def test_zip_violations_are_input_004(tmp_path, entries):
    """Mọi vi phạm của hợp đồng 1.10.0: INPUT-004, không thử lại."""
    archive = tmp_path / "x.zip"
    archive.write_bytes(zip_bytes(entries))
    with pytest.raises(AgentError) as e:
        SafeExtractor().extract_zip(archive, tmp_path / "out")
    assert code_of(e) == "INPUT-004" and not e.value.retryable


def test_zip_limits_count_real_bytes(tmp_path):
    """Trần số tệp và tổng byte (đếm byte thật, không tin cỡ khai)."""
    archive = tmp_path / "x.zip"
    archive.write_bytes(zip_bytes([(f"f{i}", b"0" * 100, None, 0) for i in range(3)]))
    with pytest.raises(AgentError, match="tệp"):
        SafeExtractor(max_files=2).extract_zip(archive, tmp_path / "o1")
    with pytest.raises(AgentError, match="vượt"):
        SafeExtractor(max_bytes=250).extract_zip(archive, tmp_path / "o2")


def test_broken_zip_is_input_004(tmp_path):
    """Zip hỏng: INPUT-004."""
    archive = tmp_path / "x.zip"
    archive.write_bytes(b"PK\x03\x04 khong phai zip")
    with pytest.raises(AgentError) as e:
        SafeExtractor().extract_zip(archive, tmp_path / "out")
    assert code_of(e) == "INPUT-004"


def test_tar_ok_and_symlink_rejected(tmp_path):
    """tar.gz thường giải được; symlink: INPUT-004."""
    good = tmp_path / "a.tar.gz"
    good.write_bytes(tar_bytes([("src/a.py", b"x=1", tarfile.REGTYPE)]))
    assert SafeExtractor().extract_tar(good, tmp_path / "out") == 1
    bad = tmp_path / "b.tar.gz"
    bad.write_bytes(tar_bytes([("lien-ket", "/etc/passwd", tarfile.SYMTYPE)]))
    with pytest.raises(AgentError) as e:
        SafeExtractor().extract_tar(bad, tmp_path / "out2")
    assert code_of(e) == "INPUT-004"


def test_fetcher_snapshot_zip_and_tar(s3, tmp_path):
    """GitRepoFetcher: bản chụp tar.gz (mặc định) và zip (origin: upload)."""
    fetcher = GitRepoFetcher(PresignedObjectIO(timeout=5))
    tar_repo = {
        "subsystemCode": "PH1",
        "repositoryPath": "nhom/kho",
        "commitV2": "a" * 40,
        "archiveV2": s3.put_object("t", tar_bytes([("a.py", b"1", tarfile.REGTYPE)])),
    }
    zip_repo = {
        "subsystemCode": "../PH2",
        "origin": "upload",
        "archiveFormat": "zip",
        "commitV2": "b" * 40,
        "archiveV2": s3.put_object("z", zip_bytes([("b.py", b"2", None, 0)])),
    }
    a = fetcher.fetch(tar_repo, tmp_path, 1 << 20)
    b = fetcher.fetch(zip_repo, tmp_path, 1 << 20)
    assert (a / "a.py").read_bytes() == b"1"
    assert b.parent == tmp_path and (b / "b.py").read_bytes() == b"2"
    with pytest.raises(AgentError) as e:
        fetcher.fetch({"subsystemCode": "X"}, tmp_path, 1 << 20)
    assert code_of(e) == "INPUT-001"


# ---------- phong bì directLlm ----------
@pytest.fixture(scope="module")
def key():
    """Khoá RSA 3072 của agent (sinh một lần cho module)."""
    return DirectKey(generate_keypair()[0])


BIND = {"commandId": "c1", "agentCode": "urd-test", "agentVersion": "1.0.0"}


def payload(**extra):
    """DirectCredentialPayload hợp lệ."""
    exp = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    return {"apiKey": "sk-ant-thu", "exp": exp, **BIND, **extra}


def test_envelope_round_trip(key):
    """Nền tảng đóng, agent mở được, đúng bản rõ."""
    assert key.open(key.seal(payload()), BIND)["apiKey"] == "sk-ant-thu"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda k, cred: {**cred, "keyId": "khac"},
        lambda k, cred: {**cred, "ciphertext": cred["ciphertext"][:-4] + "AAAA"},
        lambda k, cred: {**cred, "alg": "RSA1_5"},
        lambda k, cred: k.seal(payload(commandId="lenh-khac")),
        lambda k, cred: k.seal(payload(exp="2000-01-01T00:00:00+00:00")),
        lambda k, cred: k.seal({"exp": payload()["exp"], **BIND}),
    ],
    ids=["key-id", "tampered", "alg", "bind", "expired", "no-api-key"],
)
def test_envelope_rejections(key, mutate):
    """Sai keyId / bị sửa / alg lạ / sai lượt / hết hạn / thiếu apiKey: TASK-400."""
    cred = mutate(key, key.seal(payload()))
    with pytest.raises(AgentError) as e:
        key.open(cred, BIND)
    assert code_of(e) == "TASK-400"
    assert "sk-ant" not in str(e.value)


def test_key_too_small_is_refused():
    """Khoá agent < 3072 bit: không nhận."""
    with pytest.raises(ValueError, match="3072"):
        DirectKey(generate_keypair(2048)[0])
