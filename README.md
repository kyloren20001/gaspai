# gaspAI
GaspAI is the simple CLI-based LLM app which is configured to search and comply an answer through different documents with easy addition of new documents.

Won the GazStroyProm LLM hacathon ProStroi 3

## Installation
1) insttall python then libraries in venv, you can find them in requirements.txt
2) install latest version of sql and import an sql schema there
3) install Ollama and on of many language models inside it
4) configure .env and try to run the `main.py --help`

## Usage
1) Use `python main.py -p <path>` to process th .pdf document. This will collect the data stored in it
2) Use `python main.py -q` to ask any question and start the proccess of analysis. Might take some time on big databases
3) Use --help to see the other options (how to set a db url manually and how to set the LLM model) 





