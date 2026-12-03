-- A real skin tone for the 5 humanoid mascot themes (Action Hero, Superhero, Wizard, Pop Star,
-- Philosopher -- Robot and Arcade have no visible skin), randomly assigned once per user from a
-- realistic light-to-dark range and locked in permanently, mirroring how a level's THEME is
-- already randomly assigned once and persisted (user_level_themes). Per-user, not per-theme, so a
-- user's mascot keeps the same tone across every theme they go on to unlock, rather than it
-- changing at each level.
ALTER TABLE users ADD COLUMN mascot_skin_tone text;
