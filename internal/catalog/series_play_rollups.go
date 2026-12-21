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
