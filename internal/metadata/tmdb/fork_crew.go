package tmdb

import (
	"context"
	"slices"
	"sort"
	"strconv"
	"strings"
	"time"
)

// Fork carry: a title's creators, directors and writers as people with
// photos. Upstream's #6303 added the whole-run series cast without them. The
// series crew comes from the same aggregate credits response as that cast, so
// reading it costs no TMDB request of its own.

const (
	// maxCrewPerGroup caps the directors and the writers separately, so a
	// long-running series' directors don't push its writers out.
	maxCrewPerGroup = 8

	// CrewJobCreator is the job of a series creator, whom TMDB lists apart
	// from the crew.
	CrewJobCreator  = "Creator"
	crewJobDirector = "Director"
)

// MediaCrewMember is one creator, director or writer of a title. Job is
// TMDB's English job name, or "Creator" for a series creator.
type MediaCrewMember struct {
	Name        string
	Job         string
	ProfilePath string
}

type aggregateCrewEntry struct {
	ID          int    `json:"id"`
	Name        string `json:"name"`
	ProfilePath string `json:"profile_path"`
	Jobs        []struct {
		Job          string `json:"job"`
		EpisodeCount int    `json:"episode_count"`
	} `json:"jobs"`
}

// GetSeriesCrew returns a series' directors and writers across its whole run,
// without its creators. It shares GetSeriesCast's fetch, and returns none
// while that has no aggregate credits to offer.
func (c *Client) GetSeriesCrew(ctx context.Context, id int) ([]MediaCrewMember, error) {
	if crew, ok := c.cachedSeriesCrew(id); ok {
		return crew, nil
	}
	if _, err := c.GetSeriesCast(ctx, id); err != nil {
		return nil, err
	}
	crew, _ := c.cachedSeriesCrew(id)
	return crew, nil
}

func (c *Client) cachedSeriesCrew(id int) ([]MediaCrewMember, bool) {
	if c.seriesCrewCache == nil {
		return nil, false
	}
	cached, ok := c.seriesCrewCache.Get(strconv.Itoa(id))
	if !ok {
		return nil, false
	}
	return slices.Clone(*cached), true
}

// storeSeriesCrew keeps the crew of an aggregate credits response. It must run
// before the cast is cached, and the crew outlives the cast, so a reader that
// finds the cast finds the crew as well.
func (c *Client) storeSeriesCrew(id int, entries []aggregateCrewEntry) {
	if c.seriesCrewCache == nil || c.responseCacheTTL <= 0 {
		return
	}
	crew := normalizeAggregateCrew(entries)
	c.seriesCrewCache.Set(strconv.Itoa(id), &crew, c.responseCacheTTL+time.Minute)
}

// isWritingJob reports whether a TMDB job credits someone with writing the
// title itself. The Writing department also holds source credits such as
// "Novel" and "Characters", which are left out.
func isWritingJob(job string) bool {
	switch strings.ToLower(strings.TrimSpace(job)) {
	case "writer", "screenplay", "story", "teleplay":
		return true
	}
	return false
}

// creatorCrew lists a series' creators as crew.
func creatorCrew(people []personEntry) []MediaCrewMember {
	var out []MediaCrewMember
	for _, person := range people {
		if name := strings.TrimSpace(person.Name); name != "" {
			out = append(out, MediaCrewMember{Name: name, Job: CrewJobCreator, ProfilePath: person.ProfilePath})
		}
	}
	return out
}

// normalizeCrew lists a title's directors, then its writers, in TMDB's
// order, each group capped at maxCrewPerGroup. A person appears once per
// group, under the first matching job.
func normalizeCrew(crew []crewEntry) []MediaCrewMember {
	var directors, writers []MediaCrewMember
	seenDirector, seenWriter := map[string]bool{}, map[string]bool{}
	for _, member := range crew {
		name := strings.TrimSpace(member.Name)
		if name == "" {
			continue
		}
		key := crewKey(member.ID, name)
		entry := MediaCrewMember{Name: name, Job: strings.TrimSpace(member.Job), ProfilePath: member.ProfilePath}
		switch {
		case strings.EqualFold(entry.Job, crewJobDirector):
			if !seenDirector[key] && len(directors) < maxCrewPerGroup {
				seenDirector[key] = true
				directors = append(directors, entry)
			}
		case isWritingJob(entry.Job):
			if !seenWriter[key] && len(writers) < maxCrewPerGroup {
				seenWriter[key] = true
				writers = append(writers, entry)
			}
		}
	}
	return append(directors, writers...)
}

// normalizeAggregateCrew lists a series' directors, then its writers, each
// group by episode count and capped at maxCrewPerGroup. A writer's job is the
// writing job they hold for the most episodes.
func normalizeAggregateCrew(crew []aggregateCrewEntry) []MediaCrewMember {
	type credited struct {
		member   MediaCrewMember
		episodes int
	}
	var directors, writers []credited
	for _, member := range crew {
		name := strings.TrimSpace(member.Name)
		if name == "" {
			continue
		}
		directed, written, writingJob, writingJobEpisodes := 0, 0, "", -1
		for _, job := range member.Jobs {
			title := strings.TrimSpace(job.Job)
			switch {
			case strings.EqualFold(title, crewJobDirector):
				directed += max(job.EpisodeCount, 1)
			case isWritingJob(title):
				written += max(job.EpisodeCount, 1)
				if job.EpisodeCount > writingJobEpisodes {
					writingJob, writingJobEpisodes = title, job.EpisodeCount
				}
			}
		}
		if directed > 0 {
			directors = append(directors, credited{MediaCrewMember{Name: name, Job: crewJobDirector, ProfilePath: member.ProfilePath}, directed})
		}
		if written > 0 {
			writers = append(writers, credited{MediaCrewMember{Name: name, Job: writingJob, ProfilePath: member.ProfilePath}, written})
		}
	}
	var out []MediaCrewMember
	for _, group := range [][]credited{directors, writers} {
		sort.SliceStable(group, func(i, j int) bool { return group[i].episodes > group[j].episodes })
		if len(group) > maxCrewPerGroup {
			group = group[:maxCrewPerGroup]
		}
		for _, c := range group {
			out = append(out, c.member)
		}
	}
	return out
}

// crewKey identifies a person within one credits list: by TMDB id, or by
// name when the entry carries none.
func crewKey(id int, name string) string {
	if id > 0 {
		return strconv.Itoa(id)
	}
	return "name:" + name
}
