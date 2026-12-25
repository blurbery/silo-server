// Command catalogue is a metadata plugin that knows two made-up films with the
// same title. A search without a year answers with the older one alone, as a
// provider's top hit; a search with a year answers with the film of that year.
package main

import (
	"context"
	_ "embed"
	"strings"

	pluginv1 "github.com/Silo-Server/silo-plugin-sdk/pkg/pluginproto/silo/plugin/v1"
	sdkruntime "github.com/Silo-Server/silo-plugin-sdk/pkg/pluginsdk/runtime"
	"google.golang.org/protobuf/types/known/structpb"
)

//go:embed manifest.json
var manifestJSON []byte

type film struct {
	id, title, overview, released string
	year, runtime                 int32
	genres                        []string
}

var films = []film{
	{"99970001", "The Lantern Ferry", "A documentary about the last steam ferries on a cold northern lake, and the people who keep them running.", "1987-04-10", 1987, 74, []string{"Documentary"}},
	{"99970002", "The Lantern Ferry", "A night ferry's new pilot finds that one passenger has never once left the boat.", "2014-10-17", 2014, 108, []string{"Drama", "Mystery"}},
}

type server struct {
	pluginv1.UnimplementedMetadataProviderServer
}

func ids(f film) *structpb.Struct {
	s, _ := structpb.NewStruct(map[string]any{"tmdb": f.id})
	return s
}

func find(id string, given *structpb.Struct) *film {
	if id == "" {
		id = given.GetFields()["tmdb"].GetStringValue()
	}
	for i := range films {
		if films[i].id == id {
			return &films[i]
		}
	}
	return nil
}

func (server) Search(_ context.Context, r *pluginv1.SearchMetadataRequest) (*pluginv1.SearchMetadataResponse, error) {
	out := &pluginv1.SearchMetadataResponse{}
	wanted := find("", r.GetProviderIds())
	for i, f := range films {
		switch {
		case r.GetItemType() != "movie":
			continue
		case wanted != nil && wanted.id != f.id:
			continue
		case wanted == nil && !strings.EqualFold(strings.TrimSpace(r.GetQuery()), f.title):
			continue
		case wanted == nil && r.GetYear() == 0 && i > 0:
			continue
		case wanted == nil && r.GetYear() != 0 && r.GetYear() != f.year:
			continue
		}
		out.Results = append(out.Results, &pluginv1.ProviderSearchResult{ProviderId: f.id, ItemType: "movie", Title: f.title, OriginalTitle: f.title, Year: f.year, Overview: f.overview, ProviderIds: ids(f)})
	}
	return out, nil
}

func (server) GetMetadata(_ context.Context, r *pluginv1.GetMetadataRequest) (*pluginv1.GetMetadataResponse, error) {
	f := find(r.GetProviderId(), r.GetProviderIds())
	if f == nil {
		return &pluginv1.GetMetadataResponse{}, nil
	}
	return &pluginv1.GetMetadataResponse{Item: &pluginv1.MetadataItem{
		ProviderId: f.id, ItemType: "movie", Title: f.title, OriginalTitle: f.title, Year: f.year, Overview: f.overview,
		Genres: f.genres, ProviderIds: ids(*f), Runtime: f.runtime, OriginalLanguage: "en", ReleaseDate: f.released,
	}}, nil
}

func (server) GetImages(context.Context, *pluginv1.GetImagesRequest) (*pluginv1.GetImagesResponse, error) {
	return &pluginv1.GetImagesResponse{}, nil
}

func (server) GetPersonDetail(context.Context, *pluginv1.GetPersonDetailRequest) (*pluginv1.GetPersonDetailResponse, error) {
	return &pluginv1.GetPersonDetailResponse{}, nil
}

func (server) ResolveImageURL(context.Context, *pluginv1.ResolveImageURLRequest) (*pluginv1.ResolveImageURLResponse, error) {
	return &pluginv1.ResolveImageURLResponse{}, nil
}

func (server) ResolveImageURLs(context.Context, *pluginv1.ResolveImageURLsRequest) (*pluginv1.ResolveImageURLsResponse, error) {
	return &pluginv1.ResolveImageURLsResponse{}, nil
}

func main() {
	sdkruntime.ServeManifest(manifestJSON, "0.1.0", sdkruntime.CapabilityServers{MetadataProvider: server{}})
}
