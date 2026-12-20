"""Fetch current weather from Open-Meteo and summarize it cleanly.

Uses only the Python standard library so it runs inside any virtual environment
without extra dependencies. Falls back to a readable plain-English sentence
whenever local Ollama is disabled or unreachable.
"""

from __future__ import annotations

import argparse
import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

DEFAULT_LATITUDE = 52.52
DEFAULT_LONGITUDE = 13.41
DEFAULT_LOCATION = "Berlin"
DEFAULT_OLLAMA_MODEL = "ornith-t3:latest"
DEFAULT_OLLAMA_URL = "http://localhost:11434/api/generate"

WMO_CONDITIONS: dict[int, str] = {
    0: "Clear sky",
    1: "Mainly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Fog",
    48: "Depositing rime fog",
    51: "Light drizzle",
    53: "Moderate drizzle",
    55: "Dense drizzle",
    56: "Light freezing drizzle",
    57: "Dense freezing drizzle",
    61: "Slight rain",
    63: "Moderate rain",
    65: "Heavy rain",
    66: "Light freezing rain",
    67: "Heavy freezing rain",
    71: "Slight snow",
    73: "Moderate snow",
    75: "Heavy snow",
    77: "Snow grains",
    80: "Slight rain showers",
    81: "Moderate rain showers",
    82: "Violent rain showers",
    85: "Slight snow showers",
    86: "Heavy snow showers",
    95: "Thunderstorm",
    96: "Thunderstorm with slight hail",
    99: "Thunderstorm with heavy hail",
}


def decode_weather_code(code: Any) -> str:
    """Turn an Open-Meteo WMO weather code into a readable description."""
    try:
        num = int(code)
    except (TypeError, ValueError):
        return "Unknown conditions"
    return WMO_CONDITIONS.get(num, f"Code {num}")


def fetch_weather(
    latitude: float = DEFAULT_LATITUDE,
    longitude: float = DEFAULT_LONGITUDE,
    *,
    timeout: float = 10.0,
) -> dict[str, Any]:
    """Fetch ``current_weather`` JSON from Open-Meteo."""
    params = urllib.parse.urlencode(
        {
            "latitude": f"{float(latitude):.4f}",
            "longitude": f"{float(longitude):.4f}",
            "current_weather": "true",
        }
    )
    url = f"https://api.open-meteo.com/v1/forecast?{params}"
    req = urllib.request.Request(url, headers={"User-Agent": "DesktopWidgets-Weather/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    current = payload.get("current_weather")
    if not isinstance(current, dict):
        raise ValueError("Open-Meteo response did not include current_weather.")
    return current


def format_plain_summary(weather_data: dict[str, Any], location: str = DEFAULT_LOCATION) -> str:
    """Format a concise, readable summary without requiring an LLM."""
    label = (location or DEFAULT_LOCATION).strip()
    temp = weather_data.get("temperature")
    wind = weather_data.get("windspeed")
    condition = decode_weather_code(weather_data.get("weathercode"))

    parts: list[str] = []
    if temp is not None:
        parts.append(f"{float(temp):.1f}°C")
    parts.append(condition)
    if wind is not None:
        parts.append(f"wind {float(wind):.0f} km/h")
    return f"{label}: {', '.join(parts)}"


def summarize_with_ollama(
    weather_data: dict[str, Any],
    *,
    model: str = DEFAULT_OLLAMA_MODEL,
    location: str = DEFAULT_LOCATION,
    ollama_url: str = DEFAULT_OLLAMA_URL,
    timeout: float = 15.0,
) -> str:
    """Ask a local Ollama server for a single-sentence weather summary."""
    prompt = (
        f"Summarize the current weather for {location or DEFAULT_LOCATION} "
        f"in one concise friendly sentence: {json.dumps(weather_data)}"
    )
    body = json.dumps(
        {
            "model": model or DEFAULT_OLLAMA_MODEL,
            "prompt": prompt,
            "stream": False,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        ollama_url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        result = json.loads(resp.read().decode("utf-8"))
    text = str(result.get("response") or "").strip()
    if not text:
        raise ValueError("Ollama returned an empty summary.")
    return text


def get_weather_summary(
    *,
    latitude: float = DEFAULT_LATITUDE,
    longitude: float = DEFAULT_LONGITUDE,
    location: str = DEFAULT_LOCATION,
    use_ollama: bool = False,
    ollama_model: str = DEFAULT_OLLAMA_MODEL,
    ollama_url: str = DEFAULT_OLLAMA_URL,
    timeout: float = 10.0,
) -> tuple[str, dict[str, Any]]:
    """Fetch current weather and return ``(summary_text, raw_current_weather)``."""
    weather = fetch_weather(latitude, longitude, timeout=timeout)
    plain = format_plain_summary(weather, location=location)
    if use_ollama:
        try:
            summary = summarize_with_ollama(
                weather,
                model=ollama_model,
                location=location,
                ollama_url=ollama_url,
                timeout=max(timeout, 15.0),
            )
            return summary, weather
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            return f"{plain} (Ollama unavailable)", weather
    return plain, weather


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fetch and summarize current weather.")
    parser.add_argument("--lat", type=float, default=DEFAULT_LATITUDE, help="Latitude")
    parser.add_argument("--lon", type=float, default=DEFAULT_LONGITUDE, help="Longitude")
    parser.add_argument("--location", default=DEFAULT_LOCATION, help="Display location label")
    parser.add_argument("--use-ollama", action="store_true", help="Summarize via local Ollama")
    parser.add_argument("--ollama-model", default=DEFAULT_OLLAMA_MODEL, help="Local Ollama model name")
    args = parser.parse_args(argv)
    try:
        summary, _raw = get_weather_summary(
            latitude=args.lat,
            longitude=args.lon,
            location=args.location,
            use_ollama=args.use_ollama,
            ollama_model=args.ollama_model,
        )
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        print(f"Error fetching weather: {exc}")
        return 1
    print(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
