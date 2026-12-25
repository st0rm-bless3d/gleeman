import pytest

from gleeman.words import full_title, last_name, main_title, same_book, same_person, spoken, subtitle, title_key, words


@pytest.mark.parametrize("text, expected", [
    ("Émile, ou De l’éducation", "emile ou de leducation"),
    ("Pride & Prejudice", "pride and prejudice"),
    ("Around the World in Eighty Days", "around the world in 80 days"),
    ("The Thirty-Nine Steps", "the 39 steps"),
    ("Twenty Thousand Leagues", "20000 leagues"),
    ("20,000 Leagues", "20000 leagues"),
    ("The Hundred and One Nights", "the 101 nights"),
    ("Nineteen Eighty-Four", "1984"),
    ("Twenty Years After", "20 years after"),
    ("One, Two, Three", "1 2 3"),
])
def test_words(text, expected):
    assert " ".join(words(text)) == expected


def test_spoken_keeps_what_people_type():
    assert spoken("The Seven Lamps of Architecture") == "the seven lamps of architecture"
    assert spoken("Gulliver’s Travels!") == "gulliver's travels"


@pytest.mark.parametrize("title, main, rest", [
    ("Dracula", "Dracula", ""),
    ("Frankenstein: Or, the Modern Prometheus", "Frankenstein", "Or, the Modern Prometheus"),
    ("A Princess of Mars (Barsoom, 1)", "A Princess of Mars", "Barsoom, 1"),
])
def test_parts_of_a_title(title, main, rest):
    assert (main_title(title), subtitle(title)) == (main, rest)


def test_full_title_drops_edition_notes():
    assert full_title("Dracula (Unabridged)") == "Dracula"
    assert full_title("Emma: A Novel") == "Emma"
    assert full_title("Ascendancy (Book II: Greater Good)") == "Ascendancy: Greater Good"
    assert title_key("The Time Machine: Special Edition") == title_key("Time Machine")


@pytest.mark.parametrize("name", ["J. K. Jerome", "Jerome, J.K.", "Jerome", "Dr. J. K. Jerome", "J. K. Jerome Jr."])
def test_last_name(name):
    assert last_name(name) == "jerome"


@pytest.mark.parametrize("one, other, same", [
    ("H. G. Wells", "HG Wells", True), ("Wells, H. G.", "H.G. Wells", True), ("Wells", "Herbert George Wells", True), ("Orson Welles", "H. G. Wells", False),
    ("Charlotte Brontë", "C. Bronte", True), ("Charlotte Brontë", "Emily Brontë", False), ("", "H. G. Wells", False),
])
def test_same_person(one, other, same):
    assert same_person(one, other) is same


@pytest.mark.parametrize("title, other, series, same", [
    ("The War of the Worlds", "War of the Worlds", "", True),
    ("Walden", "Walden: Or, Life in the Woods", "", True),
    ("Barsoom", "Barsoom: The Gods of Mars", "Barsoom", False),          # the part after the colon names the book
    ("The Time Machine", "The Time Ships", "", False),
    ("20,000 Leagues Under the Sea", "Twenty Thousand Leagues Under the Sea", "", True),
])
def test_same_book(title, other, series, same):
    assert same_book(title, ["A. Writer"], other, ["A. Writer"], [series]) is same


def test_same_book_needs_the_same_author():
    assert not same_book("Poems", ["Emily Dickinson"], "Poems", ["John Keats"])
    assert not same_book("Poems", ["Emily Dickinson"], "Poems", [])                             # too short to tell without an author
    assert same_book("The War of the Worlds", ["H. G. Wells"], "The War of the Worlds", [])
