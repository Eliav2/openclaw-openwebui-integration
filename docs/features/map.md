# Maps in the chat

When the agent talks about places, a route or a day plan, the reply carries an interactive map: numbered stops on a map, the route as a line, and the same stops as a list under it, each with a button that copies its coordinates.

Applies to: Pipe (needs the `map` Gateway plugin)

## What you see

The map comes first in the reply, above the agent's words:

- A map with a numbered pin per stop and, when the agent was asked for directions, the route as a line. When the agent groups the stops by day, each day gets its own colour and a legend.
- A summary per route: mode (walk, bike or drive), distance and time.

<img src="../img/map-reply-light.png" alt="A phone chat: the question asks for two days in Lisbon on foot; the reply starts with a map titled Lisbon, two days on foot, a walk summary per day, and eight numbered pins on the streets of Lisbon, Day 1 in orange and Day 2 in blue, each day's walking route drawn between its pins" width="320">

_A two-day walking plan on a phone: one colour and one route line per day._

On a phone the map needs two fingers to move, so scrolling the chat past it still works with one. A one-finger drag leaves the map where it is and shows how to move it:

<img src="../img/map-two-fingers-light.png" alt="The same map dimmed, with Use two fingers to move the map written across it" width="320">

_A one-finger drag on the map: it stays put and says to use two fingers._

Under the map, the stops as a list, in order:

- Each with the place the geocoder matched, the agent's note when it gave one, and a **Copy** button for the coordinates. The page has no links: the coordinates are for pasting into your own maps app.
- A stop the geocoder could not find is named under the list instead of being dropped silently.

<img src="../img/map-stops-light.png" alt="The end of the reply: stop 8, Miradouro da Senhora do Monte, with its note, matched address and coordinates, its button reading Copied; under it Not placed: Tia Rosa's fado room (not found), and the map data credits; below the map's page, the agent's words, its map call folded as one line, and its answer referring to the stops by number" width="320">

_The end of the map: stop 8 just copied and the one stop the geocoder could not place, then the agent's words under the map._

Without WebGL, or when the map tiles cannot load, a drawing of the stops and the routes stays in place of the map, and the list under it works as before:

<img src="../img/map-drawing-light.png" alt="The same reply opened again without the map tiles: the title, the summaries and the legend, and in place of the map a plain drawing of the eight numbered stops and the two day routes" width="320">

_The same chat reopened in a browser that cannot reach the map tiles: the drawing stays._

The map stays in the chat: a reload, or opening the chat on another device, shows it again.

## How it works

The agent calls the `map` tool. The Gateway plugin looks the stops up (Photon, then Nominatim), routes them only when asked (OSRM on routing.openstreetmap.de), and answers with a map id and the stops. The Pipe reads the whole map from the plugin's `map.get` method, naming the chat's session, and writes it into the reply as one embedded page. The plugin gives a map only to the session whose reply made it, so a map id seen elsewhere (a shared chat, a log) shows nothing to another chat. All the services are free and need no key; the plugin keeps to their usage policies: one request per second per host, a User-Agent that names a contact, and a cache.

The map is drawn with MapLibre on OpenFreeMap tiles, loaded from a CDN with a pinned version and an integrity hash.

### What other services see

The map page is opened by the reader's browser, which asks two services for the map itself: `cdnjs.cloudflare.com` for the MapLibre script and stylesheet, and `tiles.openfreemap.org` for the style, fonts and tiles. They see the reader's IP address and browser, and the tiles name the area on screen. The Gateway host's own lookups (Photon, Nominatim, OSRM) see the places the agent asked for. The page makes no other request: the stop list, the copy buttons and the drawing need none, so without network the drawing and the list stay.

## Set up

1. Add the plugin to the Gateway: `gateway-plugins/map` of the [workspace repository](https://github.com/Eliav2/openclaw-workspace), listed in `plugins.load.paths` and enabled in `plugins.entries.map`.
2. Restart the Gateway.

Without the plugin the Pipe does nothing different. A map the Gateway no longer holds (it keeps each for an hour) is shown only if it was already written to the chat.
