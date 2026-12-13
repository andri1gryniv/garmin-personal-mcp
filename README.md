# Garmin Personal MCP

Ask your MCP client about your Garmin Connect data, including workouts, steps, sleep, heart rate variability, stress, and Body Battery. Access is read-only.

## Get started

You'll need Docker with Compose, an MCP client that can run local servers, and a [Garmin Personal API key](https://developer.garmin.com/gc-developer-program/personal/personal-api/).

1. From the project folder, build the server.

   ```sh
   docker compose build
   ```

2. Add the server to your MCP client using [the example configuration](examples/mcp.json). Replace the placeholder with the full path to your `compose.yaml` file.

3. Set `GARMIN_PERSONAL_API_KEY` in the environment your MCP client uses to launch the server. If you start the client from Bash or Zsh, enter the key at the hidden prompt, then launch the client from the same terminal.

   ```sh
   read -rs GARMIN_PERSONAL_API_KEY
   export GARMIN_PERSONAL_API_KEY
   ```

   If you use a desktop client, use its environment settings if available. For ChatGPT Desktop, see [how to use a plugin with a local MCP app](https://help.openai.com/en/articles/20001256-plugins-in-chatgpt). Keep your API key private.

## Try it

Once your client connects to Garmin, ask a question about a date or workout you've synced to Garmin Connect.

- “How many steps did I take yesterday, and what was my resting heart rate?”
- “How did I sleep last week?”
- “Summarize my last run, including time in each heart rate zone.”
