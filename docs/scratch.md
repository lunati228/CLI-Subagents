# Throwaway copies of a checkout

`csa scratch` gives an agent its own copy of the checkout you work in, uncommitted files included. What it changes there reaches your checkout only when you land it.

```bash
csa scratch make review --link node_modules   # prints the copy's folder
csa scratch diff <folder>                     # what changed there since
csa scratch land <folder>                     # apply that to the checkout it came from
csa scratch remove <folder>
```

It needs git and a checkout with at least one commit.

## make

`csa scratch make <name> [--link FOLDER]... [--folder PATH]`, run anywhere inside a checkout, makes a git worktree without a branch at the checkout's last commit. It adds all uncommitted changes and untracked files and stages them there, so `git diff HEAD` in the copy shows them. Your checkout, its index and the stash stay as they are, and no git hooks run. Line ends follow the repository's git settings, as in every worktree.

| Not in the copy | |
|---|---|
| Ignored files | `.env`, build output and dependencies. Link the folders you need |
| Git repositories inside the checkout that it doesn't track | They are named when the copy is made |
| Files of submodules | As in every new worktree |

`--link` links an ignored folder of the checkout, such as `node_modules` or `.venv`, instead of copying it (a junction on Windows, a symlink elsewhere). It is the same folder: what a program writes there also changes it for your checkout.

Copies lie in `.worktrees/<repository>-<name>` beside the repository. To keep them elsewhere, set the folder in `~/.cli-subagents/config.toml`; `--folder` names the exact folder for one copy. A place inside a git checkout is refused.

```toml
[scratch]
folder = "~/copies"   # "~/copies/{parent}" keeps repositories from different folders apart
```

`{parent}` stands for the name of the folder that the repository lies in: `~/code/work/shop` puts its copies in `~/copies/work`.

`make` also works inside a copy, for example for a reviewer who gets a copy of the builder's. `land` then goes to the copy it was made from.

## diff

`csa scratch diff <folder>` prints a patch of what changed in the copy since it was made, committed there or not. Your own uncommitted changes from before aren't in it. Linked and ignored files are left out, unless they were added to the copy's index.

## land

`csa scratch land <folder>` writes those changes into the checkout the copy came from, unstaged. It can run again after more work.

It refuses and changes nothing when a file that the copy changed was also changed in the checkout since, when something else lies in that place there (an ignored file or a link, for example), or when a submodule or a nested repository would have to be landed. Other changes in the checkout don't matter, so several copies can land one after the other. A file that already has the same content counts as landed. One that this copy landed before and hasn't changed since stays as it is in the checkout by now.

If a program keeps a file locked, landing can stop partway. It says so, and the same command goes on from there.

## remove

`csa scratch remove <folder>` deletes the copy. Links go first, as links; what they point to stays. Then it checks that the folder and its worktree entry are gone.

It refuses:

- a folder that csa didn't make, or that is something else by now;
- a copy with changes that were neither landed nor committed on a branch. It lists them; `--discard` removes the copy anyway. Ignored files don't count;
- a worktree that you locked with `git worktree lock`, and the folder your shell is in.

If a program still uses the folder, close it and run the command again.
