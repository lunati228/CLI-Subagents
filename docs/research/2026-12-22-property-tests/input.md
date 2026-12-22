# Property tests: input from other programs

`tests/test_props_input.py`. Both properties were red on 0.2.92.

| Property | New bug it found |
|---|---|
| Every ping is answered, whatever frame comes between | A frame nested too deep, a 5,000-digit id or half an emoji in an id ended the MCP server |
| Piped text and hook events arrive as written | On Windows, Python read a pipe in the code page, so `é` arrived as `Ã©` in `csa message JOB -`, `csa run -` and hook events |

Text that isn't valid UTF-8 is still read in the code page, for programs that write that way.
