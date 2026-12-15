"""Run the optional 0.8B model in its own existing Weight Space Lab environment."""

import sys

if __name__ == "__main__":
    import torch
    from transformers import AutoTokenizer, Qwen3_5ForConditionalGeneration

    path = sys.argv[1]
    tok = AutoTokenizer.from_pretrained(path, local_files_only=True)
    model = Qwen3_5ForConditionalGeneration.from_pretrained(
        path, dtype=torch.float32, local_files_only=True
    )
    torch.set_num_threads(6)
    prompt = tok.apply_chat_template(
        [{"role": "user", "content": sys.stdin.read()}],
        tokenize=False,
        enable_thinking=False,
        add_generation_prompt=True,
    )
    tokens = tok(prompt, return_tensors="pt")
    with torch.inference_mode():
        output = model.generate(**tokens, do_sample=False, max_new_tokens=90)
    print(tok.decode(output[0, tokens.input_ids.shape[1] :], skip_special_tokens=True))
