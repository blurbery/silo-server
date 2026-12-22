package notifications

import "github.com/Silo-Server/silo-server/internal/userstore"

// preserveSupersededProgress keeps the exact superseded Continue Watching query
// reachable through the notification decorator (fork carry).
func preserveSupersededProgress(wrapped, inner userstore.UserStore) userstore.UserStore {
	superseded, ok := inner.(userstore.SupersededEpisodeProgressStore)
	if !ok {
		return preserveDeviceSettings(wrapped, inner)
	}
	devices, hasSettings := inner.(userstore.DeviceSettingsStore)
	if preserved := preserveSupersededProgressOnWrapper(wrapped, superseded, devices, hasSettings); preserved != nil {
		return preserved
	}
	return preserveDeviceSettings(wrapped, inner)
}

// preserveSupersededProgressOnWrapper adds the superseded-progress capability
// to each decorator type track builds. It returns nil for any other decorator.
func preserveSupersededProgressOnWrapper(wrapped userstore.UserStore, superseded userstore.SupersededEpisodeProgressStore, devices userstore.DeviceSettingsStore, hasSettings bool) userstore.UserStore {
	switch w := wrapped.(type) {
	case *interestTrackingStoreWithDevicesAndRollup:
		if hasSettings {
			return &struct {
				*interestTrackingStoreWithDevicesAndRollup
				userstore.SupersededEpisodeProgressStore
				userstore.DeviceSettingsStore
			}{w, superseded, devices}
		}
		return &struct {
			*interestTrackingStoreWithDevicesAndRollup
			userstore.SupersededEpisodeProgressStore
		}{w, superseded}
	case *interestTrackingStoreWithDevices:
		if hasSettings {
			return &struct {
				*interestTrackingStoreWithDevices
				userstore.SupersededEpisodeProgressStore
				userstore.DeviceSettingsStore
			}{w, superseded, devices}
		}
		return &struct {
			*interestTrackingStoreWithDevices
			userstore.SupersededEpisodeProgressStore
		}{w, superseded}
	case *interestTrackingStoreWithRollup:
		if hasSettings {
			return &struct {
				*interestTrackingStoreWithRollup
				userstore.SupersededEpisodeProgressStore
				userstore.DeviceSettingsStore
			}{w, superseded, devices}
		}
		return &struct {
			*interestTrackingStoreWithRollup
			userstore.SupersededEpisodeProgressStore
		}{w, superseded}
	case *interestTrackingStore:
		if hasSettings {
			return &struct {
				*interestTrackingStore
				userstore.SupersededEpisodeProgressStore
				userstore.DeviceSettingsStore
			}{w, superseded, devices}
		}
		return &struct {
			*interestTrackingStore
			userstore.SupersededEpisodeProgressStore
		}{w, superseded}
	default:
		return nil
	}
}
