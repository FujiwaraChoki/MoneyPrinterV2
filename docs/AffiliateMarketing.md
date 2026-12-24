# AFM

This class is responsible for the Affiliate Marketing part of MPV2. It uses the [configured language model](./Configuration.md#writing-the-language-model) to generate tweets based on information about an **Amazon Product**. MPV2 will scrape the page of the product, and save the **product title**, and **product features**, thus having enough information to be able to create a pitch for the product, and post it on Twitter.

## Usage

Start `python src/main.py` and choose **Affiliate Marketing**. It needs a language model, for example your [ChatGPT plan](./Configuration.md#chatgpt). Set `headless` to `true` if you do not want to see the Firefox window.

The pitch is posted with a Twitter account that you created in MPV2 before, using the Firefox profile of that account. See [TwitterBot.md](./TwitterBot.md).

## Roadmap

Here are some features that are planned for the future:

- [ ] Scrape more information about the product, to be able to create a more detailed pitch.
- [ ] Join online communities related to the product, and post a pitch (with a link to the product) there.
- [ ] Reply to tweets that are related to the product, with a pitch for the product.
