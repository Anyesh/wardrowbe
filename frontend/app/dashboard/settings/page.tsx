'use client';

import { useState, useEffect, useRef } from 'react';
import { useSession } from 'next-auth/react';
import { Loader2, Save, RotateCcw, Check, Plus, Trash2, ChevronUp, ChevronDown, Server, MapPin, Navigation, Ruler } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Slider } from '@/components/ui/slider';
import { Switch } from '@/components/ui/switch';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { Badge } from '@/components/ui/badge';
import { usePreferences, useUpdatePreferences, useResetPreferences, useTestAIEndpoint } from '@/lib/hooks/use-preferences';
import { useUserProfile, useUpdateUserProfile } from '@/lib/hooks/use-user';
import { useAiUiEnabled, useUserAiEndpointsEnabled } from '@/lib/hooks/use-features';
import {
  getNetworkLocationUrl,
  formatReverseGeocodedLocation,
  isNetworkLocationFallbackEnabled,
  LOCATION_NAME_MAX_LENGTH,
  resolveNetworkLocation,
  geolocationFailureKey,
} from '@/lib/location';
import { CalendarCard } from '@/components/calendar/calendar-card';
import { translateCode, useDescribeError, type ErrorTranslator } from '@/lib/errors';
import { Preferences, StyleProfile, AIEndpoint } from '@/lib/types';
import { AIModelSelect } from '@/components/ai-model-select';
import { CurrencySelect } from '@/components/currency-select';
import { moveByIndex, testStillApplies, type TestedWith } from '@/lib/ai-endpoint-tests';
import { useClothingColors, useOccasionOptions } from '@/lib/hooks/use-translated-constants';
import { toF, toCelsius } from '@/lib/temperature';
import { PREFERENCE_DEFAULTS } from '@/lib/generated/preference-defaults';
import { AVOID_REPEAT_DAYS, STYLE_SCORE, TEMPERATURE_THRESHOLDS_CELSIUS } from '@/lib/generated/scales';
import { DEFAULT_STYLE_PROFILE } from '@/lib/preferences';
import { toast } from 'sonner';
import { useTranslations } from 'next-intl';

// Kept out of the catalogs because model names are example input, identical in every locale.
const EXAMPLE_VISION_MODEL = 'moondream';
const EXAMPLE_TEXT_MODEL = 'phi3:mini';

const CM_TO_IN = 0.393701;
const IN_TO_CM = 2.54;
const KG_TO_LBS = 2.20462;
const LBS_TO_KG = 0.453592;

function convertMeasurement(value: number, key: string, from: string, to: string): number {
  if (from === to) return value;
  const isWeight = key === 'weight';
  if (from === 'metric' && to === 'imperial') {
    return Math.round((isWeight ? value * KG_TO_LBS : value * CM_TO_IN) * 10) / 10;
  }
  return Math.round((isWeight ? value * LBS_TO_KG : value * IN_TO_CM) * 10) / 10;
}

const BODY_MEASUREMENT_FIELDS = [
  { key: 'height', unitMetric: 'cm', unitImperial: 'in', exampleMetric: '178', exampleImperial: '70' },
  { key: 'weight', unitMetric: 'kg', unitImperial: 'lbs', exampleMetric: '75', exampleImperial: '165' },
  { key: 'chest', unitMetric: 'cm', unitImperial: 'in', exampleMetric: '96', exampleImperial: '38' },
  { key: 'waist', unitMetric: 'cm', unitImperial: 'in', exampleMetric: '82', exampleImperial: '32' },
  { key: 'hips', unitMetric: 'cm', unitImperial: 'in', exampleMetric: '98', exampleImperial: '39' },
  { key: 'inseam', unitMetric: 'cm', unitImperial: 'in', exampleMetric: '81', exampleImperial: '32' },
] as const;

const NUMERIC_MEASUREMENT_KEYS: readonly string[] = BODY_MEASUREMENT_FIELDS.map((f) => f.key);

interface EndpointTestResult extends TestedWith {
  status: 'connected' | 'error' | 'testing' | null;
  models?: string[];
  visionModels?: string[];
  textModels?: string[];
  error?: string;
}

function ColorPicker({
  selected,
  onChange,
  label,
}: {
  selected: string[];
  onChange: (colors: string[]) => void;
  label: string;
}) {
  const clothingColors = useClothingColors();

  const toggleColor = (color: string) => {
    if (selected.includes(color)) {
      onChange(selected.filter((c) => c !== color));
    } else {
      onChange([...selected, color]);
    }
  };

  return (
    <div className="space-y-2">
      <Label>{label}</Label>
      <div className="flex flex-wrap gap-2">
        {clothingColors.map((color) => {
          const isSelected = selected.includes(color.value);
          return (
            <button
              key={color.value}
              type="button"
              onClick={() => toggleColor(color.value)}
              className={`w-8 h-8 rounded-full border-2 transition-all ${
                isSelected
                  ? 'border-primary ring-2 ring-primary/30 scale-110'
                  : 'border-muted-foreground/20 hover:border-muted-foreground/40'
              }`}
              style={{ backgroundColor: color.hex }}
              title={color.name}
            >
              {isSelected && (
                <Check
                  className={`h-4 w-4 mx-auto ${
                    color.value === 'white' || color.value === 'yellow' || color.value === 'beige'
                      ? 'text-black'
                      : 'text-white'
                  }`}
                />
              )}
            </button>
          );
        })}
      </div>
      {selected.length > 0 && (
        <div className="flex flex-wrap gap-1 mt-2">
          {selected.map((color) => {
            const colorInfo = clothingColors.find((c) => c.value === color);
            return (
              <Badge key={color} variant="secondary" className="gap-1">
                <div
                  className="w-2 h-2 rounded-full"
                  style={{ backgroundColor: colorInfo?.hex }}
                />
                {colorInfo?.name}
              </Badge>
            );
          })}
        </div>
      )}
    </div>
  );
}

function StyleSlider({
  label,
  value,
  onChange,
}: {
  label: string;
  value: number;
  onChange: (value: number) => void;
}) {
  return (
    <div className="space-y-2">
      <div className="flex justify-between items-center">
        <Label>{label}</Label>
        <span className="text-sm text-muted-foreground">{value}%</span>
      </div>
      <Slider
        value={[value]}
        onValueChange={(vals) => onChange(vals[0])}
        min={STYLE_SCORE.min}
        max={STYLE_SCORE.max}
        step={10}
      />
    </div>
  );
}

export default function SettingsPage() {
  const t = useTranslations('settings');
  const aiUiEnabled = useAiUiEnabled();
  const userAiEndpointsEnabled = useUserAiEndpointsEnabled();
  const showAiEndpoints = aiUiEnabled && userAiEndpointsEnabled;
  const tc = useTranslations('common');
  const tConst = useTranslations('constants');
  const te = useTranslations('errors') as unknown as ErrorTranslator;
  const describeError = useDescribeError();
  const { data: session } = useSession();
  const { data: preferences, isLoading } = usePreferences();
  const { data: userProfile, isLoading: isLoadingProfile } = useUserProfile();
  const updatePreferences = useUpdatePreferences();
  const resetPreferences = useResetPreferences();
  const testEndpoint = useTestAIEndpoint();
  const updateUserProfile = useUpdateUserProfile({ toastsOwnErrors: true });

  const [formData, setFormData] = useState<Partial<Preferences>>({});
  const occasions = useOccasionOptions([formData.default_occasion, preferences?.default_occasion]);
  const [hasChanges, setHasChanges] = useState(false);
  const [endpointTests, setEndpointTests] = useState<Record<number, EndpointTestResult>>({});
  const endpointName = (endpoint: AIEndpoint, index: number) =>
    endpoint.name || t('aiEndpoints.fallbackName', { number: index + 1 });

  // Location and timezone state
  const [locationName, setLocationName] = useState('');
  const [locationLat, setLocationLat] = useState('');
  const [locationLon, setLocationLon] = useState('');
  const [timezone, setTimezone] = useState('UTC');
  const [isGettingLocation, setIsGettingLocation] = useState(false);

  // Body measurements state
  type UnitSystem = 'metric' | 'imperial';
  const [measurements, setMeasurements] = useState<Record<string, string>>({});
  const [measurementsDirty, setMeasurementsDirty] = useState(false);
  const [unitSystem, setUnitSystem] = useState<UnitSystem>(() => {
    if (typeof window !== 'undefined') {
      return (localStorage.getItem('wardrowbe_unit_system') as UnitSystem) || 'metric';
    }
    return 'metric';
  });
  const unitSystemRef = useRef(unitSystem);

  useEffect(() => {
    unitSystemRef.current = unitSystem;
  }, [unitSystem]);

  useEffect(() => {
    if (userProfile) {
      setLocationName(userProfile.location_name || '');
      setLocationLat(userProfile.location_lat?.toString() || '');
      setLocationLon(userProfile.location_lon?.toString() || '');
      setTimezone(userProfile.timezone || 'UTC');

      if (userProfile.body_measurements) {
        const initial: Record<string, string> = {};
        const displayUnitSystem = unitSystemRef.current;
        for (const [key, value] of Object.entries(userProfile.body_measurements)) {
          if (NUMERIC_MEASUREMENT_KEYS.includes(key) && typeof value === 'number') {
            const converted = convertMeasurement(value, key, 'metric', displayUnitSystem);
            initial[key] = String(converted);
          } else {
            initial[key] = String(value);
          }
        }
        setMeasurements(initial);
      }
    }
  }, [userProfile]);

  const detectLocationFromNetwork = async () => {
    const response = await fetch(getNetworkLocationUrl(), {
      headers: { Accept: 'application/json' },
    });

    if (!response.ok) {
      throw new Error(`Network location lookup failed (${response.status})`);
    }

    const data = await response.json();
    const resolved = resolveNetworkLocation(data, timezone);
    setLocationLat(resolved.lat);
    setLocationLon(resolved.lon);
    if (resolved.locationName) {
      setLocationName(resolved.locationName);
    }
    if (resolved.timezone) {
      setTimezone(resolved.timezone);
    }
    return resolved;
  };

  const describeGeolocationFailure = (error: GeolocationPositionError): string =>
    t(`location.errors.${geolocationFailureKey(error.code)}`);

  const handleGetCurrentLocation = () => {
    setIsGettingLocation(true);
    const finalizeFromCoordinates = async (lat: string, lon: string) => {
      // Reverse geocode to get city name
      try {
        const response = await fetch(
          `https://nominatim.openstreetmap.org/reverse?lat=${lat}&lon=${lon}&format=json`,
          { headers: { 'User-Agent': 'WardrobeAI/1.0' } }
        );
        if (response.ok) {
          const data = await response.json();
          const nextLocationName = formatReverseGeocodedLocation(data);
          if (nextLocationName) {
            setLocationName(nextLocationName);
            return nextLocationName;
          }
        }
      } catch {
        // Ignore geocoding errors, we still have coordinates
      }

      return undefined;
    };

    const fallbackToNetworkLocation = async (reason?: string) => {
      if (!isNetworkLocationFallbackEnabled()) {
        toast.error(reason || t('location.errors.unableToDetect'));
        setIsGettingLocation(false);
        return;
      }
      try {
        await detectLocationFromNetwork();
        toast.success(
          reason
            ? t('location.approximateDetectedWithReason', { reason })
            : t('location.approximateDetected')
        );
      } catch {
        toast.error(t('location.errors.unableToDetect'));
      } finally {
        setIsGettingLocation(false);
      }
    };

    if (!navigator.geolocation) {
      void fallbackToNetworkLocation(t('location.errors.geolocationUnsupported'));
      return;
    }

    navigator.geolocation.getCurrentPosition(
      async (position) => {
        const lat = position.coords.latitude.toFixed(6);
        const lon = position.coords.longitude.toFixed(6);
        setLocationLat(lat);
        setLocationLon(lon);
        await finalizeFromCoordinates(lat, lon);
        setIsGettingLocation(false);
        toast.success(t('location.detected'));
      },
      (error) => {
        void fallbackToNetworkLocation(describeGeolocationFailure(error));
      },
      { enableHighAccuracy: true, timeout: 10000 }
    );
  };

  const handleSaveLocation = async () => {
    const lat = parseFloat(locationLat);
    const lon = parseFloat(locationLon);

    if (isNaN(lat) || isNaN(lon)) {
      toast.error(t('location.errors.invalidCoordinates'));
      return;
    }

    if (lat < -90 || lat > 90) {
      toast.error(t('location.errors.latitudeRange'));
      return;
    }

    if (lon < -180 || lon > 180) {
      toast.error(t('location.errors.longitudeRange'));
      return;
    }

    try {
      await updateUserProfile.mutateAsync({
        location_lat: lat,
        location_lon: lon,
        location_name: locationName || undefined,
        timezone: timezone,
      });
      toast.success(t('location.saved'));
    } catch (error) {
      toast.error(describeError(error, t('location.errors.saveFailed')));
    }
  };

  const hasLocationChanges = userProfile && (
    locationName !== (userProfile.location_name || '') ||
    locationLat !== (userProfile.location_lat?.toString() || '') ||
    locationLon !== (userProfile.location_lon?.toString() || '') ||
    timezone !== (userProfile.timezone || 'UTC')
  );

  const isDirty = hasChanges || measurementsDirty || !!hasLocationChanges;

  useEffect(() => {
    if (!isDirty) return;

    const onBeforeUnload = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener('beforeunload', onBeforeUnload);

    const origPush = history.pushState.bind(history);
    history.pushState = function (...args) {
      if (window.confirm(t('unsavedChanges'))) {
        origPush(...args);
      }
    };

    return () => {
      window.removeEventListener('beforeunload', onBeforeUnload);
      history.pushState = origPush;
    };
  }, [isDirty]);

  const handleToggleUnits = () => {
    const newSystem: UnitSystem = unitSystem === 'metric' ? 'imperial' : 'metric';
    const converted: Record<string, string> = {};
    for (const [key, value] of Object.entries(measurements)) {
      const trimmed = value.trim();
      if (!trimmed) { converted[key] = value; continue; }
      if (NUMERIC_MEASUREMENT_KEYS.includes(key)) {
        const num = parseFloat(trimmed);
        if (!isNaN(num)) {
          converted[key] = String(convertMeasurement(num, key, unitSystem, newSystem));
          continue;
        }
      }
      converted[key] = value;
    }
    setMeasurements(converted);
    setUnitSystem(newSystem);
    localStorage.setItem('wardrowbe_unit_system', newSystem);
  };

  const handleMeasurementChange = (key: string, value: string) => {
    setMeasurements((prev) => ({ ...prev, [key]: value }));
    setMeasurementsDirty(true);
  };

  const handleSaveMeasurements = async () => {
    const parsed: Record<string, number | string> = {};
    for (const [key, value] of Object.entries(measurements)) {
      const trimmed = value.trim();
      if (!trimmed) continue;
      if (NUMERIC_MEASUREMENT_KEYS.includes(key)) {
        const num = parseFloat(trimmed);
        if (isNaN(num) || num <= 0) {
          toast.error(t('body.errors.positiveNumber', { field: t(`body.fields.${key}`) }));
          return;
        }
        parsed[key] = convertMeasurement(num, key, unitSystem, 'metric');
      } else {
        parsed[key] = trimmed;
      }
    }
    try {
      await updateUserProfile.mutateAsync({
        body_measurements: Object.keys(parsed).length > 0 ? parsed : null,
      });
      setMeasurementsDirty(false);
      toast.success(t('body.saved'));
    } catch (error) {
      toast.error(describeError(error, t('body.saveError')));
    }
  };

  // The test result for the endpoint now at this position, if it still describes its URL and key,
  // so a result that arrives after either changed is never shown.
  const endpointTest = (index: number, endpoint: AIEndpoint) => {
    const test = endpointTests[index];
    return test && testStillApplies(test, endpoint) ? test : undefined;
  };

  // The models a successful connection test listed for this endpoint, offered in a dropdown.
  const listedModels = (index: number, endpoint: AIEndpoint) => {
    const test = endpointTest(index, endpoint);
    if (test?.status !== 'connected' || !test.models?.length) return null;
    return { vision: test.visionModels ?? [], text: test.textModels ?? [] };
  };

  // Results are kept by list position, so they move with their endpoint when the list changes.
  const moveEndpointTests = (newIndex: (oldIndex: number) => number | null) => {
    setEndpointTests((prev) => moveByIndex(prev, newIndex));
  };

  const swapEndpoints = (a: number, b: number) => {
    const updated = [...(formData.ai_endpoints || [])];
    [updated[a], updated[b]] = [updated[b], updated[a]];
    updateField('ai_endpoints', updated);
    moveEndpointTests((i) => (i === a ? b : i === b ? a : i));
  };

  // A test result describes the URL and key it ran with; once either changes it no longer applies.
  const forgetEndpointTest = (index: number) => {
    setEndpointTests((prev) => {
      if (!(index in prev)) return prev;
      const next = { ...prev };
      delete next[index];
      return next;
    });
  };

  const setEndpointModel = (index: number, field: 'vision_model' | 'text_model', model: string | null) => {
    const updated = [...(formData.ai_endpoints || [])];
    updated[index] = { ...updated[index], [field]: model };
    updateField('ai_endpoints', updated);
  };

  const handleTestEndpoint = async (index: number, endpoint: AIEndpoint) => {
    const testedWith = { url: endpoint.url, apiKey: endpoint.api_key };
    setEndpointTests((prev) => ({ ...prev, [index]: { ...testedWith, status: 'testing' } }));
    try {
      const result = await testEndpoint.mutateAsync({
        url: endpoint.url,
        id: endpoint.id,
        api_key: endpoint.api_key,
      });
      setEndpointTests((prev) => ({
        ...prev,
        [index]: {
          ...testedWith,
          status: result.status,
          models: result.available_models,
          visionModels: result.vision_models,
          textModels: result.text_models,
          error: result.error_code
            ? (translateCode(result.error_code, result.params, te) ?? t('aiEndpoints.testFailed'))
            : undefined,
        },
      }));
    } catch (error) {
      setEndpointTests((prev) => ({
        ...prev,
        [index]: { ...testedWith, status: 'error', error: describeError(error, t('aiEndpoints.testFailed')) },
      }));
    }
  };

  useEffect(() => {
    if (preferences) {
      setFormData(preferences);
      setHasChanges(false);
    }
  }, [preferences]);

  const updateField = <K extends keyof Preferences>(key: K, value: Preferences[K]) => {
    setFormData((prev) => {
      const next = { ...prev, [key]: value };
      if (key === 'color_favorites' && Array.isArray(value)) {
        next.color_avoid = (prev.color_avoid || []).filter(
          (c) => !(value as string[]).includes(c)
        );
      } else if (key === 'color_avoid' && Array.isArray(value)) {
        next.color_favorites = (prev.color_favorites || []).filter(
          (c) => !(value as string[]).includes(c)
        );
      }
      return next;
    });
    setHasChanges(true);
  };

  const updateStyleProfile = (key: keyof StyleProfile, value: number) => {
    setFormData((prev) => ({
      ...prev,
      style_profile: {
        ...(prev.style_profile || DEFAULT_STYLE_PROFILE),
        [key]: value,
      },
    }));
    setHasChanges(true);
  };

  const handleSave = async () => {
    try {
      const { ai_endpoints, ...otherPreferences } = formData;
      const endpointsEdited = ai_endpoints !== preferences?.ai_endpoints;
      // The server refuses the whole save when it carries endpoints it has switched off.
      await updatePreferences.mutateAsync(
        showAiEndpoints && endpointsEdited ? formData : otherPreferences
      );
      setHasChanges(false);
    } catch (error) {
      console.error('Failed to save preferences:', error);
    }
  };

  const handleReset = async () => {
    if (confirm(t('confirmReset'))) {
      try {
        await resetPreferences.mutateAsync();
      } catch (error) {
        console.error('Failed to reset preferences:', error);
      }
    }
  };

  if (isLoading || isLoadingProfile) {
    return (
      <div className="flex items-center justify-center py-16">
        <Loader2 className="h-8 w-8 animate-spin text-muted-foreground" />
      </div>
    );
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h1 className="text-2xl font-bold tracking-tight">{t('title')}</h1>
          <p className="text-sm text-muted-foreground">
            {t('subtitle')}
          </p>
        </div>
        <div className="flex gap-2">
          <Button variant="outline" size="sm" onClick={handleReset} disabled={resetPreferences.isPending}>
            <RotateCcw className="mr-2 h-4 w-4" />
            {t('reset')}
          </Button>
          <Button size="sm" onClick={handleSave} disabled={!hasChanges || updatePreferences.isPending}>
            {updatePreferences.isPending ? (
              <Loader2 className="mr-2 h-4 w-4 animate-spin" />
            ) : (
              <Save className="mr-2 h-4 w-4" />
            )}
            {tc('save')}
          </Button>
        </div>
      </div>

      <div className="grid gap-6">
        {/* Account Section */}
        <Card>
          <CardHeader>
            <CardTitle>{t('account.title')}</CardTitle>
            <CardDescription>{t('account.description')}</CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="grid gap-4 sm:grid-cols-2">
              <div className="space-y-2">
                <Label>{t('account.name')}</Label>
                <Input value={userProfile?.display_name || ''} disabled />
              </div>
              <div className="space-y-2">
                <Label>{t('account.email')}</Label>
                <Input value={userProfile?.email || ''} disabled />
              </div>
            </div>
          </CardContent>
        </Card>

        {/* Location Section */}
        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2">
              <MapPin className="h-5 w-5" />
              {t('location.title')}
            </CardTitle>
            <CardDescription>
              {t('location.description')}
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="space-y-2">
              <Label>{t('location.cityLabel')}</Label>
              <Input
                value={locationName}
                maxLength={LOCATION_NAME_MAX_LENGTH}
                onChange={(e) => setLocationName(e.target.value)}
                placeholder={t('location.cityPlaceholder')}
              />
            </div>
            <div className="grid gap-4 sm:grid-cols-2">
              <div className="space-y-2">
                <Label>{t('location.latitude')}</Label>
                <Input
                  type="number"
                  step="0.000001"
                  value={locationLat}
                  onChange={(e) => setLocationLat(e.target.value)}
                  placeholder={tc('example', { value: '51.5074' })}
                />
              </div>
              <div className="space-y-2">
                <Label>{t('location.longitude')}</Label>
                <Input
                  type="number"
                  step="0.000001"
                  value={locationLon}
                  onChange={(e) => setLocationLon(e.target.value)}
                  placeholder={tc('example', { value: '-0.1278' })}
                />
              </div>
            </div>
            <div className="space-y-2">
              <Label>{t('location.timezone')}</Label>
              <Select value={timezone} onValueChange={setTimezone}>
                <SelectTrigger>
                  <SelectValue placeholder={t('location.selectTimezone')} />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="UTC">{tConst('timezones.UTC')}</SelectItem>
                  <SelectItem value="America/New_York">{tConst('timezones.America/New_York')}</SelectItem>
                  <SelectItem value="America/Chicago">{tConst('timezones.America/Chicago')}</SelectItem>
                  <SelectItem value="America/Denver">{tConst('timezones.America/Denver')}</SelectItem>
                  <SelectItem value="America/Los_Angeles">{tConst('timezones.America/Los_Angeles')}</SelectItem>
                  <SelectItem value="Europe/London">{tConst('timezones.Europe/London')}</SelectItem>
                  <SelectItem value="Europe/Paris">{tConst('timezones.Europe/Paris')}</SelectItem>
                  <SelectItem value="Europe/Berlin">{tConst('timezones.Europe/Berlin')}</SelectItem>
                  <SelectItem value="Asia/Tokyo">{tConst('timezones.Asia/Tokyo')}</SelectItem>
                  <SelectItem value="Asia/Shanghai">{tConst('timezones.Asia/Shanghai')}</SelectItem>
                  <SelectItem value="Asia/Kolkata">{tConst('timezones.Asia/Kolkata')}</SelectItem>
                  <SelectItem value="Asia/Kathmandu">{tConst('timezones.Asia/Kathmandu')}</SelectItem>
                  <SelectItem value="Asia/Dubai">{tConst('timezones.Asia/Dubai')}</SelectItem>
                  <SelectItem value="Australia/Sydney">{tConst('timezones.Australia/Sydney')}</SelectItem>
                  <SelectItem value="Pacific/Auckland">{tConst('timezones.Pacific/Auckland')}</SelectItem>
                </SelectContent>
              </Select>
            </div>
            <div className="flex gap-2">
              <Button
                variant="outline"
                onClick={handleGetCurrentLocation}
                disabled={isGettingLocation}
              >
                {isGettingLocation ? (
                  <Loader2 className="h-4 w-4 mr-2 animate-spin" />
                ) : (
                  <Navigation className="h-4 w-4 mr-2" />
                )}
                {t('location.useMyLocation')}
              </Button>
              <Button
                onClick={handleSaveLocation}
                disabled={!hasLocationChanges || updateUserProfile.isPending}
              >
                {updateUserProfile.isPending ? (
                  <Loader2 className="h-4 w-4 mr-2 animate-spin" />
                ) : (
                  <Save className="h-4 w-4 mr-2" />
                )}
                {t('location.saveLocation')}
              </Button>
            </div>
            {!locationLat && !locationLon && (
              <p className="text-sm text-amber-600 dark:text-amber-400">
                {t('location.required')}
              </p>
            )}
          </CardContent>
        </Card>

        <CalendarCard />

        {/* Body Measurements */}
        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2">
              <Ruler className="h-5 w-5" />
              {t('body.title')}
            </CardTitle>
            <CardDescription>{t('body.description')}</CardDescription>
          </CardHeader>
          <CardContent className="space-y-6">
            <div className="flex items-center justify-between">
              <Label>{t('body.unitSystem')}</Label>
              <Button variant="outline" size="sm" onClick={handleToggleUnits}>
                {unitSystem === 'metric' ? t('body.metric') : t('body.imperial')}
              </Button>
            </div>

            <div>
              <Label className="text-muted-foreground mb-3 block">{t('body.bodyLabel')}</Label>
              <div className="grid gap-3 sm:grid-cols-2">
                {BODY_MEASUREMENT_FIELDS.map((field) => {
                  const unit = unitSystem === 'metric' ? field.unitMetric : field.unitImperial;
                  const placeholder = tc('example', { value: unitSystem === 'metric' ? field.exampleMetric : field.exampleImperial });
                  return (
                    <div key={field.key} className="space-y-1">
                      <Label className="text-sm">{t(`body.fields.${field.key}`)}</Label>
                      <div className="flex items-center gap-2">
                        <Input
                          type="number"
                          step="0.1"
                          min="0"
                          value={measurements[field.key] ?? ''}
                          onChange={(e) => handleMeasurementChange(field.key, e.target.value)}
                          placeholder={placeholder}
                          className="flex-1"
                        />
                        <span className="text-sm text-muted-foreground min-w-[2rem] text-center">{unit}</span>
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>

            <div>
              <Label className="text-muted-foreground mb-3 block">{t('body.sizesLabel')}</Label>
              <div className="grid gap-3 sm:grid-cols-2">
                {Object.entries({
                  shirt_size: t('body.sizeFields.shirtSize'),
                  pants_size: t('body.sizeFields.pantsSize'),
                  dress_size: t('body.sizeFields.dressSize'),
                  shoe_size: t('body.sizeFields.shoeSize'),
                }).map(([key, label]) => (
                  <div key={key} className="space-y-1">
                    <Label className="text-sm">{label}</Label>
                    <Input
                      value={measurements[key] ?? ''}
                      onChange={(e) => handleMeasurementChange(key, e.target.value)}
                      placeholder={t(`body.sizePlaceholders.${key}`)}
                    />
                  </div>
                ))}
              </div>
            </div>

            {measurementsDirty && (
              <Button
                onClick={handleSaveMeasurements}
                disabled={updateUserProfile.isPending}
                size="sm"
              >
                {updateUserProfile.isPending ? (
                  <><Loader2 className="mr-2 h-4 w-4 animate-spin" />{tc('saving')}</>
                ) : (
                  <><Save className="mr-2 h-4 w-4" />{t('body.saveMeasurements')}</>
                )}
              </Button>
            )}
          </CardContent>
        </Card>

        {/* Color Preferences */}
        <Card>
          <CardHeader>
            <CardTitle>{t('colors.favoriteColors')}</CardTitle>
            <CardDescription>
              {t('colors.description')}
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-6">
            <ColorPicker
              label={t('colors.favoriteColors')}
              selected={formData.color_favorites || []}
              onChange={(colors) => updateField('color_favorites', colors)}
            />
            <ColorPicker
              label={t('colors.colorsToAvoid')}
              selected={formData.color_avoid || []}
              onChange={(colors) => updateField('color_avoid', colors)}
            />
          </CardContent>
        </Card>

        {/* Style Profile */}
        <Card>
          <CardHeader>
            <CardTitle>{t('styleProfile.title')}</CardTitle>
            <CardDescription>
              {t('styleProfile.description')}
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-6">
            <StyleSlider
              label={tConst('styles.casual')}
              value={formData.style_profile?.casual ?? DEFAULT_STYLE_PROFILE.casual}
              onChange={(v) => updateStyleProfile('casual', v)}
            />
            <StyleSlider
              label={tConst('styles.formal')}
              value={formData.style_profile?.formal ?? DEFAULT_STYLE_PROFILE.formal}
              onChange={(v) => updateStyleProfile('formal', v)}
            />
            <StyleSlider
              label={tConst('styles.sporty')}
              value={formData.style_profile?.sporty ?? DEFAULT_STYLE_PROFILE.sporty}
              onChange={(v) => updateStyleProfile('sporty', v)}
            />
            <StyleSlider
              label={tConst('styles.minimalist')}
              value={formData.style_profile?.minimalist ?? DEFAULT_STYLE_PROFILE.minimalist}
              onChange={(v) => updateStyleProfile('minimalist', v)}
            />
            <StyleSlider
              label={tConst('styles.bold')}
              value={formData.style_profile?.bold ?? DEFAULT_STYLE_PROFILE.bold}
              onChange={(v) => updateStyleProfile('bold', v)}
            />
          </CardContent>
        </Card>

        {/* Temperature & Comfort */}
        <Card>
          <CardHeader>
            <CardTitle>{t('temperature.title')}</CardTitle>
            <CardDescription>
              {t('temperature.description')}
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="grid gap-4 sm:grid-cols-2">
              <div className="space-y-2">
                <Label>{t('temperature.unit')}</Label>
                <Select
                  value={formData.temperature_unit || PREFERENCE_DEFAULTS.temperature_unit}
                  onValueChange={(v) =>
                    updateField('temperature_unit', v as 'celsius' | 'fahrenheit')
                  }
                >
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="celsius">{t('temperature.celsius')}</SelectItem>
                    <SelectItem value="fahrenheit">{t('temperature.fahrenheit')}</SelectItem>
                  </SelectContent>
                </Select>
              </div>
              <div className="space-y-2">
                <Label>{t('temperature.sensitivity')}</Label>
                <Select
                  value={formData.temperature_sensitivity || PREFERENCE_DEFAULTS.temperature_sensitivity}
                  onValueChange={(v) =>
                    updateField('temperature_sensitivity', v as 'low' | 'normal' | 'high')
                  }
                >
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="low">{t('temperature.sensitivityOptions.low')}</SelectItem>
                    <SelectItem value="normal">{t('temperature.sensitivityOptions.normal')}</SelectItem>
                    <SelectItem value="high">{t('temperature.sensitivityOptions.high')}</SelectItem>
                  </SelectContent>
                </Select>
              </div>
            </div>
            <div className="grid gap-4 sm:grid-cols-2">
              <div className="space-y-2">
                <Label>{t('temperature.layering')}</Label>
                <Select
                  value={formData.layering_preference || PREFERENCE_DEFAULTS.layering_preference}
                  onValueChange={(v) =>
                    updateField('layering_preference', v as 'minimal' | 'moderate' | 'heavy')
                  }
                >
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="minimal">{t('temperature.layeringOptions.minimal')}</SelectItem>
                    <SelectItem value="moderate">{t('temperature.layeringOptions.moderate')}</SelectItem>
                    <SelectItem value="heavy">{t('temperature.layeringOptions.heavy')}</SelectItem>
                  </SelectContent>
                </Select>
              </div>
            </div>
            <div className="grid gap-4 sm:grid-cols-2">
              {(() => {
                const unit = formData.temperature_unit || PREFERENCE_DEFAULTS.temperature_unit;
                const isFahrenheit = unit === 'fahrenheit';
                const { cold, hot } = TEMPERATURE_THRESHOLDS_CELSIUS;
                const coldC = formData.cold_threshold ?? cold.default;
                const hotC = formData.hot_threshold ?? hot.default;
                const display = (celsius: number) => (isFahrenheit ? Math.round(toF(celsius)) : celsius);
                return (
                  <>
                    <div className="space-y-2">
                      <Label>{t('temperature.coldThreshold', { unit: isFahrenheit ? '\u00b0F' : '\u00b0C' })}</Label>
                      <Input
                        type="number"
                        value={display(coldC)}
                        onChange={(e) => {
                          const raw = e.target.value === '' ? display(cold.default) : parseInt(e.target.value);
                          updateField('cold_threshold', isFahrenheit ? Math.round(toCelsius(raw)) : raw);
                        }}
                        min={display(cold.min)}
                        max={display(cold.max)}
                      />
                    </div>
                    <div className="space-y-2">
                      <Label>{t('temperature.hotThreshold', { unit: isFahrenheit ? '\u00b0F' : '\u00b0C' })}</Label>
                      <Input
                        type="number"
                        value={display(hotC)}
                        onChange={(e) => {
                          const raw = e.target.value === '' ? display(hot.default) : parseInt(e.target.value);
                          updateField('hot_threshold', isFahrenheit ? Math.round(toCelsius(raw)) : raw);
                        }}
                        min={display(hot.min)}
                        max={display(hot.max)}
                      />
                    </div>
                  </>
                );
              })()}
            </div>
          </CardContent>
        </Card>

        {/* Recommendation Settings */}
        <Card>
          <CardHeader>
            <CardTitle>{t('recommendations.title')}</CardTitle>
            <CardDescription>
              {t('recommendations.description')}
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="grid gap-4 sm:grid-cols-2">
              <div className="space-y-2">
                <Label>{t('recommendations.defaultOccasion')}</Label>
                <Select
                  value={formData.default_occasion || PREFERENCE_DEFAULTS.default_occasion}
                  onValueChange={(v) => updateField('default_occasion', v)}
                >
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {occasions.map((o) => (
                      <SelectItem key={o.value} value={o.value}>
                        {o.label}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
              <div className="space-y-2">
                <Label>{t('recommendations.varietyLevel')}</Label>
                <Select
                  value={formData.variety_level || PREFERENCE_DEFAULTS.variety_level}
                  onValueChange={(v) =>
                    updateField('variety_level', v as 'low' | 'moderate' | 'high')
                  }
                >
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="low">{t('recommendations.varietyOptions.low')}</SelectItem>
                    <SelectItem value="moderate">{t('recommendations.varietyOptions.moderate')}</SelectItem>
                    <SelectItem value="high">{t('recommendations.varietyOptions.high')}</SelectItem>
                  </SelectContent>
                </Select>
              </div>
            </div>
            <div className="grid gap-4 sm:grid-cols-2">
              <div className="space-y-2">
                <Label>{t('recommendations.avoidRepeatDays')}</Label>
                <Input
                  type="number"
                  value={formData.avoid_repeat_days ?? AVOID_REPEAT_DAYS.default}
                  onChange={(e) => updateField('avoid_repeat_days', e.target.value === '' ? AVOID_REPEAT_DAYS.default : parseInt(e.target.value))}
                  min={AVOID_REPEAT_DAYS.min}
                  max={AVOID_REPEAT_DAYS.max}
                />
              </div>
              <div className="space-y-2">
                <Label>{t('recommendations.preferUnderused')}</Label>
                <Select
                  value={
                    (formData.prefer_underused_items ?? PREFERENCE_DEFAULTS.prefer_underused_items)
                      ? 'yes'
                      : 'no'
                  }
                  onValueChange={(v) => updateField('prefer_underused_items', v === 'yes')}
                >
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="yes">{t('recommendations.yes')}</SelectItem>
                    <SelectItem value="no">{t('recommendations.no')}</SelectItem>
                  </SelectContent>
                </Select>
              </div>
            </div>
          </CardContent>
        </Card>

        {/* Purchase prices */}
        <Card>
          <CardHeader>
            <CardTitle>{t('prices.title')}</CardTitle>
            <CardDescription>
              {t('prices.description')}
            </CardDescription>
          </CardHeader>
          <CardContent>
            <div className="grid gap-4 sm:grid-cols-2">
              <div className="space-y-2">
                <Label htmlFor="settings-currency">{t('prices.currency')}</Label>
                <CurrencySelect
                  id="settings-currency"
                  value={formData.currency ?? null}
                  onChange={(currency) => updateField('currency', currency)}
                />
              </div>
            </div>
          </CardContent>
        </Card>

        {showAiEndpoints && (
          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-2">
                <Server className="h-5 w-5" />
                {t('aiEndpoints.title')}
              </CardTitle>
              <CardDescription>
                {t('aiEndpoints.description')}
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-4">
              {(formData.ai_endpoints || []).length === 0 ? (
                <p className="text-sm text-muted-foreground">
                  {t('aiEndpoints.noEndpoints')}
                </p>
              ) : (
                <div className="space-y-3">
                  {(formData.ai_endpoints || []).map((endpoint, index) => {
                    const test = endpointTest(index, endpoint);
                    return (
                    <div
                      key={index}
                      className={`border rounded-lg p-4 space-y-3 ${
                        !endpoint.enabled ? 'opacity-60 bg-muted/50' : ''
                      }`}
                    >
                      <div className="space-y-2">
                        {/* Header row */}
                        <div className="flex items-center justify-between gap-2">
                          <div className="flex items-center gap-2 min-w-0">
                            <div className="flex flex-col shrink-0">
                              <Button
                                variant="ghost"
                                size="icon"
                                className="h-5 w-5 p-0"
                                disabled={index === 0}
                                onClick={() => swapEndpoints(index - 1, index)}
                                aria-label={t('aiEndpoints.moveUp', { name: endpointName(endpoint, index) })}
                              >
                                <ChevronUp className="h-3 w-3" />
                              </Button>
                              <Button
                                variant="ghost"
                                size="icon"
                                className="h-5 w-5 p-0"
                                disabled={index === (formData.ai_endpoints || []).length - 1}
                                onClick={() => swapEndpoints(index, index + 1)}
                                aria-label={t('aiEndpoints.moveDown', { name: endpointName(endpoint, index) })}
                              >
                                <ChevronDown className="h-3 w-3" />
                              </Button>
                            </div>
                            <span className="font-medium text-sm truncate">
                              {endpointName(endpoint, index)}
                            </span>
                          </div>
                          <div className="flex items-center gap-1 shrink-0">
                            <Switch
                              checked={endpoint.enabled}
                              onCheckedChange={(checked) => {
                                const updated = [...(formData.ai_endpoints || [])];
                                updated[index] = { ...updated[index], enabled: checked };
                                updateField('ai_endpoints', updated);
                              }}
                            />
                            <Button
                              variant="ghost"
                              size="icon"
                              className="h-7 w-7 text-destructive"
                              onClick={() => {
                                const updated = (formData.ai_endpoints || []).filter((_, i) => i !== index);
                                updateField('ai_endpoints', updated);
                                moveEndpointTests((i) => (i === index ? null : i > index ? i - 1 : i));
                              }}
                              aria-label={t('aiEndpoints.removeEndpoint', { name: endpointName(endpoint, index) })}
                            >
                              <Trash2 className="h-4 w-4" />
                            </Button>
                          </div>
                        </div>
                        {/* Status badges and test button */}
                        <div className="flex items-center gap-2 flex-wrap">
                          <Badge variant={endpoint.enabled ? 'default' : 'secondary'} className="text-xs">
                            {endpoint.enabled ? t('aiEndpoints.active') : t('aiEndpoints.disabled')}
                          </Badge>
                          {test?.status === 'connected' && (
                            <Badge variant="outline" className="text-xs text-green-600 border-green-600">
                              {t('aiEndpoints.connected')}
                            </Badge>
                          )}
                          {test?.status === 'error' && (
                            <Badge variant="outline" className="text-xs text-red-600 border-red-600">
                              {t('aiEndpoints.error')}
                            </Badge>
                          )}
                          <Button
                            variant="outline"
                            size="sm"
                            className="h-6 text-xs ml-auto"
                            onClick={() => handleTestEndpoint(index, endpoint)}
                            disabled={test?.status === 'testing' || !endpoint.url}
                          >
                            {test?.status === 'testing' ? (
                              <Loader2 className="h-3 w-3 animate-spin mr-1" />
                            ) : null}
                            {t('aiEndpoints.testConnection')}
                          </Button>
                        </div>
                      </div>
                      {/* Test Results */}
                      {test?.status === 'connected' && test?.models && (
                        <div className="text-xs space-y-1 p-2 bg-green-50 dark:bg-green-950 rounded overflow-hidden">
                          <p className="font-medium text-green-700 dark:text-green-300">
                            {t('aiEndpoints.modelsAvailable', { count: test.models?.length ?? 0 })}
                          </p>
                          {test.visionModels && test.visionModels!.length > 0 && (
                            <p className="text-green-600 dark:text-green-400 truncate" title={test.visionModels?.join(', ')}>
                              {t('aiEndpoints.visionModels', { models: test.visionModels?.slice(0, 3).join(', ') ?? '' })}
                              {(test.visionModels?.length || 0) > 3 && '...'}
                            </p>
                          )}
                          {test.textModels && test.textModels!.length > 0 && (
                            <p className="text-green-600 dark:text-green-400 truncate" title={test.textModels?.join(', ')}>
                              {t('aiEndpoints.textModels', { models: test.textModels?.slice(0, 3).join(', ') ?? '' })}
                              {(test.textModels?.length || 0) > 3 && '...'}
                            </p>
                          )}
                        </div>
                      )}
                      {test?.status === 'error' && (
                        <div className="text-xs p-2 bg-red-50 dark:bg-red-950 rounded text-red-600 dark:text-red-400 break-words">
                          {test.error}
                        </div>
                      )}
                      <div className="grid gap-3 sm:grid-cols-2">
                        <div className="space-y-1">
                          <Label className="text-xs">{t('aiEndpoints.fields.name')}</Label>
                          <Input
                            value={endpoint.name}
                            onChange={(e) => {
                              const updated = [...(formData.ai_endpoints || [])];
                              updated[index] = { ...updated[index], name: e.target.value };
                              updateField('ai_endpoints', updated);
                            }}
                            placeholder={t('aiEndpoints.placeholders.name')}
                            className="h-8"
                          />
                        </div>
                        <div className="space-y-1">
                          <Label className="text-xs">{t('aiEndpoints.fields.url')}</Label>
                          <Input
                            value={endpoint.url}
                            onChange={(e) => {
                              const updated = [...(formData.ai_endpoints || [])];
                              updated[index] = { ...updated[index], url: e.target.value };
                              updateField('ai_endpoints', updated);
                              forgetEndpointTest(index);
                            }}
                            placeholder="http://localhost:11434/v1"
                            className="h-8"
                          />
                        </div>
                        <div className="space-y-1 sm:col-span-2">
                          <Label className="text-xs" htmlFor={`ai-endpoint-key-${index}`}>
                            {t('aiEndpoints.fields.apiKey')}
                          </Label>
                          <div className="flex gap-2">
                            <Input
                              id={`ai-endpoint-key-${index}`}
                              type="password"
                              autoComplete="off"
                              value={endpoint.api_key ?? ''}
                              onChange={(e) => {
                                const updated = [...(formData.ai_endpoints || [])];
                                const current = updated[index];
                                // An emptied field keeps whatever key the endpoint still has (its own, or
                                // the server's for an older endpoint); after "Remove key" it stays removed.
                                const keepsStoredKey = current.has_api_key || current.uses_server_key;
                                updated[index] = {
                                  ...current,
                                  api_key: e.target.value || (keepsStoredKey ? undefined : ''),
                                };
                                updateField('ai_endpoints', updated);
                                forgetEndpointTest(index);
                              }}
                              placeholder={
                                endpoint.has_api_key
                                  ? t('aiEndpoints.placeholders.apiKeySaved')
                                  : endpoint.uses_server_key
                                    ? t('aiEndpoints.placeholders.apiKeyServer')
                                    : t('aiEndpoints.placeholders.apiKey')
                              }
                              className="h-8"
                            />
                            {endpoint.has_api_key && endpoint.api_key === undefined && (
                              <Button
                                variant="outline"
                                size="sm"
                                className="h-8 text-xs shrink-0"
                                onClick={() => {
                                  const updated = [...(formData.ai_endpoints || [])];
                                  updated[index] = { ...updated[index], api_key: '', has_api_key: false };
                                  updateField('ai_endpoints', updated);
                                  forgetEndpointTest(index);
                                }}
                              >
                                {t('aiEndpoints.removeKey')}
                              </Button>
                            )}
                          </div>
                          <p className="text-xs text-muted-foreground">{t('aiEndpoints.apiKeyHint')}</p>
                        </div>
                        <div className="space-y-1">
                          <Label className="text-xs" htmlFor={`ai-endpoint-vision-${index}`}>
                            {t('aiEndpoints.fields.visionModel')}
                          </Label>
                          {listedModels(index, endpoint) ? (
                            <AIModelSelect
                              id={`ai-endpoint-vision-${index}`}
                              kind="vision"
                              value={endpoint.vision_model}
                              visionModels={listedModels(index, endpoint)!.vision}
                              textModels={listedModels(index, endpoint)!.text}
                              onChange={(model) => setEndpointModel(index, 'vision_model', model)}
                            />
                          ) : (
                            <Input
                              id={`ai-endpoint-vision-${index}`}
                              value={endpoint.vision_model ?? ''}
                              onChange={(e) => setEndpointModel(index, 'vision_model', e.target.value || null)}
                              placeholder={EXAMPLE_VISION_MODEL}
                              className="h-8"
                            />
                          )}
                        </div>
                        <div className="space-y-1">
                          <Label className="text-xs" htmlFor={`ai-endpoint-text-${index}`}>
                            {t('aiEndpoints.fields.textModel')}
                          </Label>
                          {listedModels(index, endpoint) ? (
                            <AIModelSelect
                              id={`ai-endpoint-text-${index}`}
                              kind="text"
                              value={endpoint.text_model}
                              visionModels={listedModels(index, endpoint)!.vision}
                              textModels={listedModels(index, endpoint)!.text}
                              onChange={(model) => setEndpointModel(index, 'text_model', model)}
                            />
                          ) : (
                            <Input
                              id={`ai-endpoint-text-${index}`}
                              value={endpoint.text_model ?? ''}
                              onChange={(e) => setEndpointModel(index, 'text_model', e.target.value || null)}
                              placeholder={EXAMPLE_TEXT_MODEL}
                              className="h-8"
                            />
                          )}
                        </div>
                        <p className="text-xs text-muted-foreground sm:col-span-2">
                          {t('aiEndpoints.modelsOptionalHint')}
                          {!listedModels(index, endpoint) && ` ${t('aiEndpoints.pickAfterTest')}`}
                        </p>
                      </div>
                    </div>
                  );
                  })}
                </div>
              )}
              <div className="flex gap-2">
                <Button
                  variant="outline"
                  className="flex-1"
                  onClick={() => {
                    const newEndpoint: AIEndpoint = {
                      name: `Endpoint ${(formData.ai_endpoints || []).length + 1}`,
                      url: 'http://localhost:11434/v1',
                      vision_model: 'moondream',
                      text_model: 'phi3:mini',
                      enabled: true,
                    };
                    updateField('ai_endpoints', [...(formData.ai_endpoints || []), newEndpoint]);
                  }}
                >
                  <Plus className="h-4 w-4 mr-2" />
                  {t('aiEndpoints.addEndpoint')}
                </Button>
                {hasChanges && (
                  <Button onClick={handleSave} disabled={updatePreferences.isPending}>
                    {updatePreferences.isPending ? (
                      <Loader2 className="h-4 w-4 animate-spin mr-2" />
                    ) : (
                      <Save className="h-4 w-4 mr-2" />
                    )}
                    {tc('save')}
                  </Button>
                )}
              </div>
            </CardContent>
          </Card>
        )}
      </div>
    </div>
  );
}
