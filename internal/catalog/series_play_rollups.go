package catalog

import "fmt"

// Plays and resume points are stored under the episode's content ID, so a
// series row never matches them directly. The fragments below credit them to
// the series. None of them depends on the catalog row being tested, so the
// profile's plays are not read again for every title. Each applies the
// profile's hide cutoff to the episode, the item a history removal or a mark
// unwatched names.

// seriesInProgressClause is the in_progress rule for a scope that can hold a
// series. A title matches through its own resume point, as
// buildInProgressClause has it, and a series through an available episode's:
// the episodes SeriesWatchCounts counts as in progress, plus a watched episode
// the profile is part way through again.
//
// A show between episodes does not count: with one episode finished and the
// next not started, there is no resume point, so the series is not in progress
// however many episodes are left.
//
// The IDs come from an uncorrelated IN rather than an OR of correlated EXISTS,
// which PostgreSQL would evaluate for every catalog row. Both ID columns are
// NOT NULL, so NOT IN is safe for the negated rule.
func (qb *QueryBuilder) seriesInProgressClause(value bool) string {
	qb.args = append(qb.args, qb.userID, qb.profileID)
	resumable := fmt.Sprintf(`uwp.user_id = $%[1]d
		  AND uwp.profile_id = $%[2]d
		  AND uwp.position_seconds > 0
		  AND NOT EXISTS (
			SELECT 1
			FROM user_history_hidden_items hhi
			WHERE hhi.user_id = $%[1]d
			  AND hhi.profile_id = $%[2]d
			  AND hhi.media_item_id = uwp.media_item_id
			  AND uwp.updated_at <= hhi.hidden_before
		  )`, qb.argIdx, qb.argIdx+1)
	qb.argIdx += 2
	operator := "IN"
	if !value {
		operator = "NOT IN"
	}
	return fmt.Sprintf(`%[1]s.content_id %[2]s (
		SELECT uwp.media_item_id
		FROM user_watch_progress uwp
		WHERE %[3]s
		UNION ALL
		SELECT episodes.series_id
		FROM user_watch_progress uwp
		JOIN episodes ON episodes.content_id = uwp.media_item_id
		WHERE %[3]s
		  AND %[4]s
	)`, qb.alias, operator, resumable, episodeAvailabilityPredicate)
}

// seriesPlaysJoin counts each series' plays for playsSortPlan: the sum of its
// episodes' plays, so three episodes watched once are three plays. An
// episode's plays are counted as playsSortPlan counts a title's: its visible
// finished history rows, or one for a finished progress row without any.
// userstore.SeriesEpisodeRollupStore's SeriesPlayCounts must count the same
// plays, since a card shows its number.
//
// History and progress are read once each and combined by grouping on the
// episode, where every group has a play, so one without history counts as one.
// Asking of each progress row whether the episode has history (NOT EXISTS)
// gives the same count, but a planner that expects little history may then
// rescan all of the profile's for every progress row. Both groupings follow
// the join to episodes, whose statistics help the planner judge their size.
func (qb *QueryBuilder) seriesPlaysJoin() string {
	return fmt.Sprintf(
		`LEFT JOIN (
			SELECT per_episode.series_id AS content_id, SUM(per_episode.plays)::bigint AS play_count
			FROM (
				SELECT ep.series_id, GREATEST(COUNT(*) FILTER (WHERE played.in_history), 1) AS plays
				FROM (
					SELECT uwh.media_item_id, TRUE AS in_history
					FROM user_watch_history uwh
					WHERE uwh.user_id = $%[1]d
					  AND uwh.profile_id = $%[2]d
					  AND uwh.completed = TRUE
					  AND %[4]s
					UNION ALL
					SELECT uwp.media_item_id, FALSE
					FROM user_watch_progress uwp
					LEFT JOIN user_history_hidden_items hhi
						ON hhi.user_id = $%[1]d
					   AND hhi.profile_id = $%[2]d
					   AND hhi.media_item_id = uwp.media_item_id
					WHERE uwp.user_id = $%[1]d
					  AND uwp.profile_id = $%[2]d
					  AND uwp.completed = TRUE
					  AND (hhi.media_item_id IS NULL OR uwp.updated_at > hhi.hidden_before)
				) played
				JOIN episodes ep ON ep.content_id = played.media_item_id
				GROUP BY ep.series_id, ep.content_id
			) per_episode
			GROUP BY per_episode.series_id
		) sort_series_plays ON sort_series_plays.content_id = %[3]s.content_id`,
		qb.argIdx, qb.argIdx+1, qb.alias, HistoryCountsAsWatchedSQL("uwh"),
	)
}

// seriesProgressJoin gives each series the profile is part way through its
// watched share for progressSortPlan: watched episodes over available ones, by
// the counts of userstore.SeriesWatchCounts, whose ProgressRatio a card shows.
// An episode part way through starts its series but adds nothing to the share,
// so a series with no episode finished is at 0. A finished series has no
// ratio, like a finished movie, which keeps no resume point.
//
// The sort needs the share of every started series on every page, so for a
// long history a lookup per watched episode costs too much. An episode ID
// embeds its series' anchor (episode-<provider>-<id>-…), so a series' episodes,
// their availability and the profile's rows for them are each one key range in
// ID order, read together. seriesWatchCountsSQL in pgstore relies on the same
// split, and must count the same episodes:
//
//   - touched walks the profile's episode IDs from one anchor to the next, two
//     seeks per anchor however many episodes were played. Each step looks past
//     every ID with the anchor it found, so the walk always moves forward.
//   - shows is every series that may be started: the one each touched anchor
//     names, any other owning an episode in that range (an ID kept when an
//     episode moved between series), and those of played episodes whose ID has
//     no anchor, looked up by key. Extra series are harmless.
//   - counts reads one series: its anchored range, then its episodes outside
//     the range, from idx_episodes_series_unanchored, whose predicate must stay
//     identical to the NOT starts_with below, with a key lookup for each.
//     Availability, plays and the hide cutoff meet in one GROUP BY per episode,
//     so nothing is joined that a wrong row estimate could turn into a rescan.
//
// LATERAL and OFFSET 0 keep every read of episodes and episode_libraries
// bound to one series, anchor or ID; joined freely, the planner could read
// those tables whole. The range is repeated on episode_libraries because the
// planner does not carry it over from the equality, and the series is tested
// outside the fence so that it does not expect a single row and look up the
// availability of each episode instead.
func (qb *QueryBuilder) seriesProgressJoin() string {
	return fmt.Sprintf(
		`LEFT JOIN (
			%s
			SELECT shows.series_id AS content_id,
				CASE
					WHEN counts.started AND counts.watched < counts.total
					THEN counts.watched::double precision / counts.total
				END AS progress_ratio
			FROM shows
			CROSS JOIN LATERAL (
				%s
			) counts
		) sort_series_progress ON sort_series_progress.content_id = %s.content_id`,
		qb.touchedShowsSQL(), qb.showCountsSQL(), qb.alias,
	)
}

// touchedShowsSQL is seriesProgressJoin's WITH list: shows, with each one's
// series ID and the range [id_from, id_to) of its anchored episode IDs.
func (qb *QueryBuilder) touchedShowsSQL() string {
	// nextID is the profile's first played or started episode ID from lower on.
	nextID := func(lower string) string {
		return fmt.Sprintf(`LEAST((
					SELECT uwh.media_item_id
					FROM user_watch_history uwh
					WHERE uwh.user_id = $%[1]d
					  AND uwh.profile_id = $%[2]d
					  AND uwh.completed = TRUE
					  AND uwh.media_item_id >= %[3]s
					  AND uwh.media_item_id < 'episode.'
					ORDER BY uwh.media_item_id
					LIMIT 1
				), (
					SELECT uwp.media_item_id
					FROM user_watch_progress uwp
					WHERE uwp.user_id = $%[1]d
					  AND uwp.profile_id = $%[2]d
					  AND uwp.media_item_id >= %[3]s
					  AND uwp.media_item_id < 'episode.'
					ORDER BY uwp.media_item_id
					LIMIT 1
				))`, qb.argIdx, qb.argIdx+1, lower)
	}
	// anchorEnd follows every ID that shares touched.item_id's anchor: a period
	// sorts right after the hyphen that ends the anchor.
	const anchorEnd = `('episode-' || split_part(touched.item_id, '-', 2) || '-' || split_part(touched.item_id, '-', 3) || '.')`
	return fmt.Sprintf(
		`WITH RECURSIVE touched AS (
				SELECT %[1]s AS item_id
				UNION ALL
				SELECT %[2]s
				FROM touched
				WHERE touched.item_id IS NOT NULL
			), shows AS MATERIALIZED (
				SELECT found.series_id,
					('episode-' || substr(found.series_id, 8) || '-') COLLATE "C" AS id_from,
					('episode-' || substr(found.series_id, 8) || '.') COLLATE "C" AS id_to
				FROM (
					SELECT holder.series_id
					FROM (
						SELECT touched.item_id AS id_from, %[3]s AS id_to,
							'series-' || split_part(touched.item_id, '-', 2) || '-' || split_part(touched.item_id, '-', 3) AS series_id
						FROM touched
						WHERE touched.item_id IS NOT NULL
					) anchor
					CROSS JOIN LATERAL (
						SELECT anchor.series_id
						UNION ALL
						SELECT e.series_id
						FROM episodes e
						WHERE e.content_id >= anchor.id_from
						  AND e.content_id < anchor.id_to
						  AND e.series_id <> anchor.series_id
						OFFSET 0
					) holder
					UNION
					SELECT holder.series_id
					FROM (
						SELECT uwh.media_item_id
						FROM user_watch_history uwh
						WHERE uwh.user_id = $%[4]d
						  AND uwh.profile_id = $%[5]d
						  AND uwh.completed = TRUE
						  AND (uwh.media_item_id < 'episode-' OR uwh.media_item_id >= 'episode.')
						UNION ALL
						SELECT uwp.media_item_id
						FROM user_watch_progress uwp
						WHERE uwp.user_id = $%[4]d
						  AND uwp.profile_id = $%[5]d
						  AND (uwp.media_item_id < 'episode-' OR uwp.media_item_id >= 'episode.')
					) unanchored
					CROSS JOIN LATERAL (
						SELECT e.series_id
						FROM episodes e
						WHERE e.content_id = unanchored.media_item_id
						OFFSET 0
					) holder
				) found
			)`,
		nextID("'episode-'"), nextID(anchorEnd), anchorEnd, qb.argIdx, qb.argIdx+1,
	)
}

// showCountsSQL counts one of seriesProgressJoin's shows: its available
// episodes, those watched, and whether any was started.
func (qb *QueryBuilder) showCountsSQL() string {
	inSeriesRange := func(column string) string {
		return fmt.Sprintf("%[1]s >= shows.id_from AND %[1]s < shows.id_to", column)
	}
	return fmt.Sprintf(
		`SELECT COUNT(*) FILTER (WHERE episode.available) AS total,
					COUNT(*) FILTER (WHERE episode.available
						AND episode.watched_at > COALESCE(episode.hidden_before, '-infinity')) AS watched,
					BOOL_OR(episode.available
						AND episode.seen_at > COALESCE(episode.hidden_before, '-infinity')) AS started
				FROM (
					SELECT BOOL_OR(found.available) AS available,
						MAX(found.watched_at) AS watched_at,
						MAX(found.seen_at) AS seen_at,
						MAX(found.hidden_before) AS hidden_before
					FROM (
						SELECT ranged.content_id AS episode_id, TRUE AS available,
							NULL::timestamptz AS watched_at, NULL::timestamptz AS seen_at, NULL::timestamptz AS hidden_before
						FROM (
							SELECT e.content_id, e.series_id
							FROM episodes e
							WHERE %[1]s
							  AND EXISTS (
								SELECT 1
								FROM episode_libraries el
								WHERE el.episode_id = e.content_id
								  AND %[2]s
							  )
							OFFSET 0
						) ranged
						WHERE ranged.series_id = shows.series_id
						UNION ALL
						%[3]s
						UNION ALL
						SELECT looked_up.*
						FROM episodes e
						CROSS JOIN LATERAL (
							SELECT e.content_id, TRUE, NULL::timestamptz, NULL::timestamptz, NULL::timestamptz
							UNION ALL
							%[4]s
							OFFSET 0
						) looked_up
						WHERE e.series_id = shows.series_id
						  AND NOT starts_with(e.content_id, 'episode-' || substr(e.series_id, 8) || '-')
						  AND EXISTS (SELECT 1 FROM episode_libraries el WHERE el.episode_id = e.content_id)
					) found
					GROUP BY found.episode_id
				) episode`,
		inSeriesRange("e.content_id"), inSeriesRange("el.episode_id"),
		qb.viewerEpisodeRowsSQL(inSeriesRange),
		qb.viewerEpisodeRowsSQL(func(column string) string { return column + " = e.content_id" }),
	)
}

// viewerEpisodeRowsSQL lists what the profile stored for some episodes, for
// showCountsSQL: when it finished them, when it played them at all (finished or
// left a resume point), and the hide cutoff that applies to both. matches
// returns the condition on the given ID column that picks the episodes.
func (qb *QueryBuilder) viewerEpisodeRowsSQL(matches func(column string) string) string {
	return fmt.Sprintf(`SELECT uwh.media_item_id, FALSE, uwh.watched_at, uwh.watched_at, NULL::timestamptz
						FROM user_watch_history uwh
						WHERE uwh.user_id = $%[1]d
						  AND uwh.profile_id = $%[2]d
						  AND uwh.completed = TRUE
						  AND %[3]s
						UNION ALL
						SELECT uwp.media_item_id, FALSE, CASE WHEN uwp.completed THEN uwp.updated_at END, uwp.updated_at, NULL::timestamptz
						FROM user_watch_progress uwp
						WHERE uwp.user_id = $%[1]d
						  AND uwp.profile_id = $%[2]d
						  AND (uwp.completed = TRUE OR uwp.position_seconds > 0)
						  AND %[4]s
						UNION ALL
						SELECT hhi.media_item_id, FALSE, NULL::timestamptz, NULL::timestamptz, hhi.hidden_before
						FROM user_history_hidden_items hhi
						WHERE hhi.user_id = $%[1]d
						  AND hhi.profile_id = $%[2]d
						  AND %[5]s`,
		qb.argIdx, qb.argIdx+1, matches("uwh.media_item_id"), matches("uwp.media_item_id"), matches("hhi.media_item_id"))
}

// seriesNotPlayedSQL keeps, for alias mi, every title that is not a series and
// each series the viewer has not played. userArg and profileArg are the
// viewer's placeholders. conditions ("AND ..." over the episode plays, alias
// uwh) limits which plays count, and having ("HAVING ...") how many it takes;
// either may be empty.
//
// NOT IN rather than NOT EXISTS, so that PostgreSQL reads the history once
// into a hash and still walks the weighted-rating index in order up to the
// row limit: an anti-join would lose that order, or repeat the read per title.
// series_id is NOT NULL, so NOT IN is safe. The type test skips the read when
// no series is a candidate, as in a movie library.
func seriesNotPlayedSQL(userArg, profileArg int, conditions, having string) string {
	return fmt.Sprintf(`(mi.type <> 'series' OR mi.content_id NOT IN (
		SELECT ep.series_id
		FROM user_watch_history uwh
		JOIN episodes ep ON ep.content_id = uwh.media_item_id
		WHERE uwh.user_id = $%d
		  AND uwh.profile_id = $%d
		  AND %s
		  %s
		GROUP BY ep.series_id
		%s
	))`, userArg, profileArg, HistoryCountsAsWatchedSQL("uwh"), conditions, having)
}
