-- Gates a level's theme behind actually winning its quest game (Atari-Adventure-style maze crawl,
-- one shared engine re-skinned per theme -- confirmed with the user), not just crossing the point
-- threshold. A level's theme is still randomly assigned the moment points qualify (get_or_assign_theme,
-- unchanged), but it only becomes the ACTIVE mascot/PDF theme once this row's `unlocked` flips true.
-- Level 1 (robot) never gets a row here and is always implicitly unlocked -- no quest needed to start.
ALTER TABLE user_level_themes ADD COLUMN unlocked boolean NOT NULL DEFAULT false;
ALTER TABLE user_level_themes ADD COLUMN unlocked_at timestamptz;
