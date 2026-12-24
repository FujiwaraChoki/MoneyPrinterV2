import json

import pytest

from automation_project import use_folder

import contacts


@pytest.fixture(autouse=True)
def project(tmp_path, monkeypatch):
    return use_folder(monkeypatch, tmp_path)


def test_contacts_and_opt_outs_are_remembered():
    assert contacts.get_block_reason("info@hotel.ch") == ""

    contacts.add_contacted("Info@Hotel.ch", "Hotel ü")
    assert contacts.add_opt_out(" Kontakt@Pension.ch ") is True
    assert contacts.add_opt_out("kontakt@pension.ch") is False

    assert contacts.get_block_reason("INFO@hotel.ch") == "was already contacted"
    assert contacts.get_block_reason("kontakt@pension.ch") == "opted out"
    assert contacts.get_block_reason("info@pension.ch") == ""
    assert contacts.get_contacted()[0]["company"] == "Hotel ü"

    contacts.remove_contacted("info@hotel.ch")
    assert contacts.get_block_reason("info@hotel.ch") == ""


def test_a_whole_domain_can_opt_out():
    contacts.add_opt_out("@hotel.ch")

    assert contacts.get_block_reason("info@hotel.ch") == "opted out"
    assert contacts.get_block_reason("info@mail.hotel.ch") == "opted out"
    assert contacts.get_block_reason("info@grandhotel.ch") == ""


@pytest.mark.parametrize("email", ["", "hotel.ch", "info@", "info@hotel", "a b@hotel.ch", "a@b.ch, c@d.ch"])
def test_anything_else_is_not_an_address(email):
    with pytest.raises(ValueError, match="not an email address"):
        contacts.add_opt_out(email)
    assert contacts.get_opt_outs() == []


@pytest.mark.parametrize("content", ["{", "[]", '{"opt_outs": [1]}', '{"opt_outs": [{"date": "x"}]}'])
def test_a_broken_list_is_never_replaced_by_an_empty_one(project, content):
    path = project / ".mp" / "outreach.json"
    path.write_text(content)

    for action in (
        lambda: contacts.get_block_reason("a@b.ch"),
        lambda: contacts.add_opt_out("a@b.ch"),
        lambda: contacts.add_contacted("a@b.ch", "x"),
    ):
        with pytest.raises(contacts.ContactsError, match="cannot be read"):
            action()
    assert path.read_text() == content


def test_a_list_written_by_hand_works(project):
    (project / ".mp" / "outreach.json").write_text(
        json.dumps({"opt_outs": [{"email": "A@B.ch"}], "note": "mine"})
    )
    assert contacts.get_block_reason("a@b.ch") == "opted out"
    contacts.add_contacted("c@d.ch", "C")
    assert json.loads((project / ".mp" / "outreach.json").read_text())["note"] == "mine"
