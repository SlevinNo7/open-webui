"""The tool loop of the wiki agent, run as a ``wiki_job`` (fork:notes-graph).

The model is called through upstream's ``generate_chat_completion`` (not streamed, native
tool calls in the OpenAI format; upstream converts Ollama responses to it). It runs with
the triggering user, so upstream's model access check applies, and every tool goes
through a ``WikiWorkspace`` with that user's note rights.

A job stops when the model answers without a tool call (``succeeded``), when it is
cancelled (``cancelled``) or at a limit: steps, tokens or wall clock (``failed`` with
``stop_reason``). Changes made before a stop stay and can be undone like any other.

Cancelling is cooperative: the loop checks before every model call and every tool call,
and stops waiting for a model answer at once. Within one process a cancel only sets an
event so the loop can still store its result; a job running in another worker sees the
``cancelled`` status in the database at its next check.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from open_webui.notes_graph import okf
from open_webui.notes_graph.wiki.agent.config import PRODUCER, effective_config
from open_webui.notes_graph.wiki.agent.tools import call_tool, tool_specs
from open_webui.notes_graph.wiki.agent.workspace import WikiWorkspace
from open_webui.notes_graph.wiki.models import WikiJobForm, WikiJobModel, WikiModel, Wikis

log = logging.getLogger(__name__)

Completion = Callable[[Any, dict, Any], Awaitable[Any]]

AGENT_KINDS = ('ingest', 'lint', 'query')
READ_ONLY_KINDS = ('query',)

_tasks: dict[str, asyncio.Task] = {}
_cancel_events: dict[str, asyncio.Event] = {}

SYSTEM_PROMPT = """You maintain the wiki "{name}", a knowledge base in the Open Knowledge Format (OKF). \
Every page is Markdown with YAML frontmatter.

How to work:
- Start with wiki_index, then use wiki_search and wiki_read to see what exists. Update existing pages \
instead of creating duplicates.
- Every page needs frontmatter with `type` (for example concept, person, project, howto), `title` and a \
one-sentence `description`. Record where knowledge comes from in `sources`.
- Keep each page about one topic and link related pages with [[Title]].
- Change only what the task needs and never invent facts.
- After changing pages, add one wiki_log entry that says what changed and why.
- Finish with a short summary for the user in the language of the task."""

QUERY_PROMPT = """You answer questions from the wiki "{name}", a knowledge base in the Open Knowledge \
Format (OKF). Use wiki_index, wiki_search and wiki_read, answer only from what the pages say, and cite \
the pages you used as [[Title]]. Say so when the wiki does not contain the answer. You cannot change \
pages in this job."""


AUTONOMY_PROMPTS = {
    'suggest': 'Your writes are proposals: a human reviews each one before it changes the wiki. '
    'wiki_read shows your own proposed version. Mention in your summary what you proposed.',
    'draft': 'New pages you create are saved as drafts. Changes to existing pages are proposals that '
    'a human reviews before they change the wiki.',
}


class JobLimitError(Exception):
    """Too many jobs run in this process."""


class _Stop(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def agent_actor(model_id: str | None) -> str:
    return okf.agent_actor(PRODUCER, model_id or 'unknown')


def system_prompt(wiki: WikiModel, kind: str, config: dict) -> str:
    prompt = (QUERY_PROMPT if kind in READ_ONLY_KINDS else SYSTEM_PROMPT).format(name=wiki.name)
    if config.get('types') and kind not in READ_ONLY_KINDS:
        prompt += '\n\nPage types of this wiki: ' + ', '.join(config['types']) + '.'
    if kind not in READ_ONLY_KINDS and config.get('autonomy') in AUTONOMY_PROMPTS:
        prompt += '\n\n' + AUTONOMY_PROMPTS[config['autonomy']]
    instructions = (config.get('instructions') or '').strip()
    if instructions:
        prompt += f'\n\nInstructions for this wiki:\n{instructions}'
    return prompt


def build_messages(wiki: WikiModel, job: WikiJobModel, config: dict) -> list[dict]:
    data = job.input or {}
    messages = [{'role': 'system', 'content': system_prompt(wiki, job.kind, config)}]
    if isinstance(data.get('messages'), list):
        messages += [m for m in data['messages'] if isinstance(m, dict) and m.get('role') in ('user', 'assistant')]
    if data.get('prompt'):
        messages.append({'role': 'user', 'content': str(data['prompt'])})
    return messages


def default_completion() -> Completion:
    """Upstream's chat completion, with the user's model access check (tests replace this)."""
    from open_webui.utils.chat import generate_chat_completion

    return generate_chat_completion


# --------------------------------------------------------------------------- jobs


def running_job_ids() -> list[str]:
    return list(_tasks)


async def create_job(
    wiki: WikiModel, user, kind: str, prompt: str | None = None, model: str | None = None, **extra
) -> WikiJobModel:
    """Stores a queued job. Raises ``ValueError`` without a model or for a kind the agent does not run."""
    if kind not in AGENT_KINDS:
        raise ValueError(f'the agent does not run {kind} jobs')
    config = await effective_config(wiki)
    model_id = model or config.get('model')
    if not model_id:
        raise ValueError('no model is configured for this wiki')
    if config['allowed_models'] and model_id not in config['allowed_models']:
        raise ValueError(f'model {model_id} is not allowed for wikis')
    if not prompt and not extra.get('messages'):
        raise ValueError('a job needs a prompt')
    return await Wikis.insert_new_job(
        wiki.id, user.id, WikiJobForm(kind=kind, model=model_id, input={'prompt': prompt, **extra})
    )


async def launch(request, job: WikiJobModel, user, *, completion: Completion | None = None) -> asyncio.Task:
    """Runs the job in the background of this process."""
    wiki = await Wikis.get_wiki_by_id(job.wiki_id)
    config = await effective_config(wiki) if wiki else {'max_concurrent_jobs': 1}
    if len(_tasks) >= config['max_concurrent_jobs']:
        await Wikis.finish_job(job.id, 'failed', result={'stop_reason': 'busy', 'error': 'too many jobs running'})
        raise JobLimitError('too many wiki jobs are running')
    _cancel_events[job.id] = asyncio.Event()
    task = asyncio.create_task(run_job(request, job.id, user, completion=completion))
    _tasks[job.id] = task

    def _done(t: asyncio.Task, job_id: str = job.id) -> None:
        _tasks.pop(job_id, None)
        _cancel_events.pop(job_id, None)
        if not t.cancelled() and t.exception() is not None:
            log.error('wiki job %s crashed: %s', job_id, t.exception())

    task.add_done_callback(_done)
    return task


async def cancel_job(job_id: str) -> WikiJobModel | None:
    """Cancels a queued or running job. Returns the job, or None if it had already ended."""
    event = _cancel_events.get(job_id)
    if event is not None and job_id in _tasks:
        event.set()
        await asyncio.wait({_tasks[job_id]}, timeout=10)
        return await Wikis.get_job_by_id(job_id)
    return await Wikis.finish_job(job_id, 'cancelled', result={'stop_reason': 'cancelled'})


# --------------------------------------------------------------------------- loop


def _as_dict(response: Any) -> dict:
    if isinstance(response, dict):
        return response
    body = getattr(response, 'body', None)
    if isinstance(body, (bytes, bytearray, str)):
        try:
            value = json.loads(body)
            if isinstance(value, dict):
                return value
        except ValueError:
            pass
    raise RuntimeError(f'unexpected model response: {type(response).__name__}')


def _tokens(usage: dict | None) -> tuple[int, int]:
    usage = usage or {}

    def first(*keys):
        for key in keys:
            value = usage.get(key)
            if isinstance(value, (int, float)):
                return int(value)
        return 0

    return (
        first('prompt_tokens', 'input_tokens', 'prompt_eval_count'),
        first('completion_tokens', 'output_tokens', 'eval_count'),
    )


async def _is_cancelled(job_id: str, event: asyncio.Event) -> bool:
    if event.is_set():
        return True
    job = await Wikis.get_job_by_id(job_id)
    return job is None or job.status != 'running'


async def _await_model(coro: Awaitable, event: asyncio.Event, deadline: float) -> Any:
    model_task = asyncio.ensure_future(coro)
    cancel_task = asyncio.ensure_future(event.wait())
    try:
        done, _ = await asyncio.wait(
            {model_task, cancel_task},
            timeout=max(0.0, deadline - time.monotonic()),
            return_when=asyncio.FIRST_COMPLETED,
        )
    finally:
        cancel_task.cancel()
    if model_task in done:
        return model_task.result()
    model_task.cancel()
    raise _Stop('cancelled' if event.is_set() else 'timeout')


async def _loop(request, job: WikiJobModel, wiki: WikiModel, user, workspace, config, completion, event, state):
    read_only = job.kind in READ_ONLY_KINDS
    messages = build_messages(wiki, job, config)
    tools = tool_specs(read_only, job.kind, job.input)
    deadline = time.monotonic() + config['job_timeout']

    for _ in range(config['max_steps']):
        if await _is_cancelled(job.id, event):
            raise _Stop('cancelled')
        if state['usage']['total_tokens'] >= config['max_tokens']:
            raise _Stop('max_tokens')

        form = {
            'model': job.model,
            'messages': messages,
            'tools': tools,
            'stream': False,
            'metadata': {'wiki_id': wiki.id, 'wiki_job_id': job.id},
        }
        response = _as_dict(await _await_model(completion(request, form, user), event, deadline))
        state['steps'] += 1
        if response.get('error'):
            error = response['error']
            raise RuntimeError(error.get('message') if isinstance(error, dict) else str(error))

        prompt_tokens, completion_tokens = _tokens(response.get('usage'))
        usage = state['usage']
        usage['prompt_tokens'] += prompt_tokens
        usage['completion_tokens'] += completion_tokens
        usage['total_tokens'] += prompt_tokens + completion_tokens

        choices = response.get('choices') or []
        if not choices:
            raise RuntimeError('model returned no choices')
        message = choices[0].get('message') or {}
        content = message.get('content') or ''
        tool_calls = [c for c in (message.get('tool_calls') or []) if isinstance(c, dict)]
        if not tool_calls:
            state['answer'] = content
            return 'done'

        messages.append({'role': 'assistant', 'content': content, 'tool_calls': tool_calls})
        for index, call in enumerate(tool_calls):
            if await _is_cancelled(job.id, event):
                raise _Stop('cancelled')
            function = call.get('function') or {}
            name = function.get('name') or ''
            result = await call_tool(
                workspace, name, function.get('arguments'), read_only=read_only, kind=job.kind, job_input=job.input
            )
            state['tool_calls'].append({'name': name, 'error': result.get('error')})
            messages.append(
                {
                    'role': 'tool',
                    'tool_call_id': call.get('id') or f'call_{state["steps"]}_{index}',
                    'name': name,
                    'content': json.dumps(result, ensure_ascii=False, default=str),
                }
            )
        if time.monotonic() >= deadline:
            raise _Stop('timeout')
    raise _Stop('max_steps')


async def run_job(request, job_id: str, user, *, completion: Completion | None = None) -> WikiJobModel | None:
    """Runs a queued job to its end and returns it. Returns the job unchanged if it was not queued."""
    completion = completion or default_completion()

    job = await Wikis.start_job(job_id)
    if job is None:
        return await Wikis.get_job_by_id(job_id)
    wiki = await Wikis.get_wiki_by_id(job.wiki_id)
    if wiki is None:
        return await Wikis.finish_job(job_id, 'failed', result={'error': 'wiki not found'})

    config = await effective_config(wiki)
    event = _cancel_events.setdefault(job_id, asyncio.Event())
    actor = agent_actor(job.model)
    workspace = WikiWorkspace(wiki, user, actor=actor, job_id=job_id, config=config)
    state: dict[str, Any] = {
        'steps': 0,
        'answer': None,
        'tool_calls': [],
        'usage': {'prompt_tokens': 0, 'completion_tokens': 0, 'total_tokens': 0},
    }
    error = None
    try:
        reason = await _loop(request, job, wiki, user, workspace, config, completion, event, state)
    except _Stop as stop:
        reason = stop.reason
    except Exception as e:
        log.exception('wiki job %s failed', job_id)
        reason, error = 'error', str(e) or type(e).__name__

    if workspace.change_ids and not workspace.log_ids:
        try:
            await workspace.write_log(
                f'{len(workspace.changed_notes)} page(s) changed by a {job.kind} job.', kind=job.kind.capitalize()
            )
        except Exception:
            log.exception('wiki job %s: log entry failed', job_id)

    status = {'done': 'succeeded', 'cancelled': 'cancelled'}.get(reason, 'failed')
    result = {
        'stop_reason': reason,
        'answer': state['answer'],
        'steps': state['steps'],
        'tool_calls': state['tool_calls'],
        'changes': workspace.change_ids,
        # Pending proposals (autonomy 'suggest' or 'draft'), reviewed in the wiki's history.
        'proposals': workspace.proposal_ids,
        'pages': sorted(workspace.changed_notes),
        'actor': actor,
        'autonomy': config.get('autonomy'),
    }
    if error:
        result['error'] = error
    finished = await Wikis.finish_job(job_id, status, result=result, usage=state['usage'])
    _cancel_events.pop(job_id, None)
    return finished or await Wikis.get_job_by_id(job_id)
