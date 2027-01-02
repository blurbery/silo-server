-- +goose Up
-- The foreign keys and triggers need these locks. A scan can write the
-- tables in a different order. Release the whole set on a short wait so
-- the scan can finish, then retry within the normal migration deadline.
-- PostgreSQL cancels an autovacuum only for a session that has waited
-- deadlock_timeout (1 second by default), so every tenth attempt first waits
-- longer for each table on its own. Holding no other lock then, it cannot
-- deadlock with a writer.
-- +goose StatementBegin
DO $$
DECLARE
    previous_timeout text := current_setting('lock_timeout');
    attempt integer := 0;
    target text;
BEGIN
    LOOP
        attempt := attempt + 1;
        IF attempt % 10 = 0 THEN
            PERFORM set_config('lock_timeout', '2s', true);
            FOREACH target IN ARRAY ARRAY['media_files', 'episodes', 'scan_runs', 'episode_libraries'] LOOP
                BEGIN
                    EXECUTE format('LOCK TABLE public.%I IN SHARE ROW EXCLUSIVE MODE', target);
                    -- Leaving the block by an exception releases the lock.
                    RAISE lock_not_available;
                EXCEPTION WHEN lock_not_available OR deadlock_detected THEN
                    NULL;
                END;
            END LOOP;
        END IF;
        PERFORM set_config('lock_timeout', '100ms', true);
        BEGIN
            LOCK TABLE public.media_files, public.episodes, public.scan_runs, public.episode_libraries
                IN SHARE ROW EXCLUSIVE MODE;
            EXIT;
        EXCEPTION WHEN lock_not_available OR deadlock_detected THEN
            PERFORM pg_sleep(0.05);
        END;
    END LOOP;
    PERFORM set_config('lock_timeout', previous_timeout, true);
END;
$$;
-- +goose StatementEnd

-- media_files holds the first episode's date. Later episodes can have
-- different dates, and each can return on its own while the file is missing.
CREATE TABLE public.spanned_episode_holds (
    episode_id text COLLATE "C" NOT NULL REFERENCES public.episodes(content_id) ON UPDATE CASCADE ON DELETE CASCADE,
    media_file_id bigint NOT NULL REFERENCES public.media_files(id) ON DELETE CASCADE,
    first_seen_at timestamptz NOT NULL,
    first_seen_scan_run_id text REFERENCES public.scan_runs(id) ON DELETE SET NULL,
    PRIMARY KEY (episode_id, media_file_id)
);
CREATE INDEX idx_spanned_episode_holds_file ON public.spanned_episode_holds (media_file_id);
CREATE INDEX idx_spanned_episode_holds_run ON public.spanned_episode_holds (first_seen_scan_run_id)
    WHERE first_seen_scan_run_id IS NOT NULL;

-- Match the missing files using catalog.spannedEpisodeJoin's file order,
-- MaxEpisodeSpan and rule for unlisted episodes. Lock the file against a
-- concurrent relink until its hold is in place.
-- +goose StatementBegin
CREATE FUNCTION public.hold_spanned_episode_first_seen() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO public.spanned_episode_holds AS h
        (episode_id, media_file_id, first_seen_at, first_seen_scan_run_id)
    SELECT o.episode_id, mf.id, o.first_seen_at, o.first_seen_scan_run_id
    FROM old_rows o
    JOIN public.episodes covered ON covered.content_id = o.episode_id
    JOIN public.episodes first ON first.series_id = covered.series_id
        AND COALESCE(first.file_season_number, first.season_number) = COALESCE(covered.file_season_number, covered.season_number)
        AND COALESCE(first.file_episode_number, first.episode_number)
            BETWEEN COALESCE(covered.file_episode_number, covered.episode_number) - 10
                AND COALESCE(covered.file_episode_number, covered.episode_number) - 1
    JOIN public.media_files mf ON mf.episode_id = first.content_id
        AND mf.media_folder_id = o.media_folder_id
        AND mf.missing_since IS NOT NULL
        AND mf.multi_episode_end > mf.multi_episode_start
        AND COALESCE(covered.file_episode_number, covered.episode_number) BETWEEN mf.multi_episode_start AND mf.multi_episode_end
    WHERE NOT covered.unlisted OR covered.metadata_source = 'scanner_fallback'
       OR NOT EXISTS (
           SELECT 1 FROM public.episodes listed
           WHERE listed.series_id = covered.series_id AND NOT listed.unlisted
             AND COALESCE(listed.file_season_number, listed.season_number) = COALESCE(covered.file_season_number, covered.season_number)
             AND COALESCE(listed.file_episode_number, listed.episode_number) = COALESCE(covered.file_episode_number, covered.episode_number)
       )
    FOR SHARE OF mf
    ON CONFLICT (episode_id, media_file_id) DO UPDATE
        SET first_seen_at = EXCLUDED.first_seen_at, first_seen_scan_run_id = EXCLUDED.first_seen_scan_run_id
        WHERE EXCLUDED.first_seen_at < h.first_seen_at;
    RETURN NULL;
END;
$$;
-- +goose StatementEnd

CREATE TRIGGER episode_libraries_hold_spanned_first_seen
AFTER DELETE ON public.episode_libraries REFERENCING OLD TABLE AS old_rows
FOR EACH STATEMENT EXECUTE FUNCTION public.hold_spanned_episode_first_seen();

-- The file may itself have returned since removal. Its folder still scopes
-- the hold. As for a direct file, restore before publishing, then recheck
-- after a possible wait on a concurrent delete. ON CONFLICT DO NOTHING
-- never fires the AFTER trigger and cannot consume another writer's hold.
-- +goose StatementBegin
CREATE FUNCTION public.restore_spanned_episode_first_seen() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    held public.spanned_episode_holds%ROWTYPE;
BEGIN
    SELECT h.* INTO held
    FROM public.spanned_episode_holds h
    JOIN public.media_files mf ON mf.id = h.media_file_id
    WHERE h.episode_id = NEW.episode_id AND mf.media_folder_id = NEW.media_folder_id
    ORDER BY h.first_seen_at, h.media_file_id
    LIMIT 1;
    IF NOT FOUND THEN
        RETURN NEW;
    END IF;

    IF TG_WHEN = 'BEFORE' THEN
        IF NEW.first_seen_at IS NULL OR held.first_seen_at < NEW.first_seen_at THEN
            NEW.first_seen_at := held.first_seen_at;
            NEW.first_seen_scan_run_id := held.first_seen_scan_run_id;
        END IF;
        RETURN NEW;
    END IF;

    IF held.first_seen_at < NEW.first_seen_at THEN
        UPDATE public.episode_libraries
        SET first_seen_at = held.first_seen_at, first_seen_scan_run_id = held.first_seen_scan_run_id
        WHERE episode_id = NEW.episode_id AND media_folder_id = NEW.media_folder_id
          AND first_seen_at > held.first_seen_at;
    END IF;
    RETURN NULL;
END;
$$;
-- +goose StatementEnd

CREATE TRIGGER episode_libraries_restore_spanned_first_seen
BEFORE INSERT OR UPDATE OF episode_id, media_folder_id ON public.episode_libraries
FOR EACH ROW EXECUTE FUNCTION public.restore_spanned_episode_first_seen();
CREATE TRIGGER episode_libraries_recheck_spanned_first_seen
AFTER INSERT OR UPDATE OF episode_id, media_folder_id ON public.episode_libraries
FOR EACH ROW EXECUTE FUNCTION public.restore_spanned_episode_first_seen();

-- Clear the used holds at commit, and never wait for one. The trash sweep
-- deletes the same rows while it locks their episodes, so deleting them
-- earlier could deadlock with it. A locked hold goes with the sweep's file.
-- +goose StatementBegin
CREATE FUNCTION public.clear_spanned_episode_holds() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    DELETE FROM public.spanned_episode_holds
    WHERE (episode_id, media_file_id) IN (
        SELECT h.episode_id, h.media_file_id
        FROM public.spanned_episode_holds h
        JOIN public.media_files mf ON mf.id = h.media_file_id
        WHERE h.episode_id = NEW.episode_id AND mf.media_folder_id = NEW.media_folder_id
          -- The transaction may have removed the membership again.
          AND EXISTS (SELECT 1 FROM public.episode_libraries el
                      WHERE el.episode_id = NEW.episode_id AND el.media_folder_id = NEW.media_folder_id)
        FOR UPDATE OF h SKIP LOCKED
    );
    RETURN NULL;
END;
$$;
-- +goose StatementEnd
CREATE CONSTRAINT TRIGGER episode_libraries_clear_spanned_holds
AFTER INSERT OR UPDATE OF episode_id, media_folder_id ON public.episode_libraries
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW EXECUTE FUNCTION public.clear_spanned_episode_holds();

-- A different link must never give the old episode's date to another library.
-- +goose StatementBegin
CREATE FUNCTION public.drop_spanned_episode_holds() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    DELETE FROM public.spanned_episode_holds WHERE media_file_id = OLD.id;
    RETURN NULL;
END;
$$;
-- +goose StatementEnd
CREATE TRIGGER media_files_drop_spanned_episode_holds
AFTER UPDATE OF episode_id, media_folder_id, multi_episode_start, multi_episode_end ON public.media_files
FOR EACH ROW WHEN (
    OLD.multi_episode_end > OLD.multi_episode_start AND (
        OLD.episode_id IS DISTINCT FROM NEW.episode_id OR OLD.media_folder_id IS DISTINCT FROM NEW.media_folder_id
        OR OLD.multi_episode_start IS DISTINCT FROM NEW.multi_episode_start
        OR OLD.multi_episode_end IS DISTINCT FROM NEW.multi_episode_end
    )
) EXECUTE FUNCTION public.drop_spanned_episode_holds();

-- +goose Down
-- The previous schema has nowhere to keep later episodes' dates. Drain
-- writers before checking, including a scan committing while we wait.
SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
SET LOCAL lock_timeout = '2s';
LOCK TABLE public.media_files, public.episode_libraries, public.spanned_episode_holds
    IN ACCESS EXCLUSIVE MODE;
-- +goose StatementBegin
DO $$
BEGIN
    -- A hold can outlive its use when a sweep or a move raced the restore.
    -- Its episode has the date back, so only the others matter.
    IF EXISTS (
        SELECT 1 FROM public.spanned_episode_holds h
        JOIN public.media_files mf ON mf.id = h.media_file_id
        WHERE NOT EXISTS (SELECT 1 FROM public.episode_libraries el
                          WHERE el.episode_id = h.episode_id AND el.media_folder_id = mf.media_folder_id)
    ) THEN
        RAISE EXCEPTION 'Cannot roll back while missing files hold episode dates. Retry after the episodes return or the missing files expire.';
    END IF;
END;
$$;
-- +goose StatementEnd

DROP TRIGGER media_files_drop_spanned_episode_holds ON public.media_files;
DROP TRIGGER episode_libraries_clear_spanned_holds ON public.episode_libraries;
DROP TRIGGER episode_libraries_recheck_spanned_first_seen ON public.episode_libraries;
DROP TRIGGER episode_libraries_restore_spanned_first_seen ON public.episode_libraries;
DROP TRIGGER episode_libraries_hold_spanned_first_seen ON public.episode_libraries;
DROP FUNCTION public.drop_spanned_episode_holds();
DROP FUNCTION public.clear_spanned_episode_holds();
DROP FUNCTION public.restore_spanned_episode_first_seen();
DROP FUNCTION public.hold_spanned_episode_first_seen();
DROP TABLE public.spanned_episode_holds;
