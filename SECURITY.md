# Security policy

## Reporting a vulnerability

Please do not open a public issue for a security problem. Use GitHub's private
vulnerability reporting instead:

<https://github.com/ppruchnerovic/drover/security/advisories/new>

You will get an acknowledgement within a week. The project is maintained in spare
time, so a fix may take longer, and you will be told what to expect.

## Supported versions

Only the latest release gets fixes.

## What counts

drover runs on your machine, reads the session files of your coding agents and talks to
your local herdr. Those session files hold your prompts, the agents' outputs and
whatever secrets passed through them, so the things worth reporting are:

- session content (prompts, tool outputs, secrets) leaking through
  `drover snapshot --json`, drover's logs or the statusline cache in
  `~/.cache/drover/`, beyond what the TUI itself shows (directory, branch, title,
  model, numbers, the one-line tool call summaries and subagent descriptions);
- drover taking any herdr action other than focusing a pane (`herdr agent focus`), or
  being made to;
- drover writing anywhere outside its cache directory, `$XDG_CACHE_HOME/drover/`
  (default `~/.cache/drover/`), for example through a crafted session ID or path;
- `drover statusline` changing the wrapped statusline command's input, output or exit
  code.

Wrong context numbers, missing subagents and other bugs in what drover shows are
ordinary [issues](https://github.com/ppruchnerovic/drover/issues).
