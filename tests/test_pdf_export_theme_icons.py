from pmo_agents.pdf_export.theme_icons import theme_icon_data_uri


def test_theme_icon_data_uri_is_a_real_png_data_uri():
    uri = theme_icon_data_uri("robot")
    assert uri.startswith("data:image/png;base64,")


def test_theme_icon_data_uri_differs_per_theme():
    robot = theme_icon_data_uri("robot")
    wizard = theme_icon_data_uri("fantasy")
    superhero = theme_icon_data_uri("superhero")
    assert robot != wizard != superhero


def test_theme_icon_data_uri_falls_back_to_robot_for_an_unknown_theme():
    assert theme_icon_data_uri("not_a_real_theme") == theme_icon_data_uri("robot")


def test_theme_icon_data_uri_is_cached():
    assert theme_icon_data_uri("arcade") is theme_icon_data_uri("arcade")
