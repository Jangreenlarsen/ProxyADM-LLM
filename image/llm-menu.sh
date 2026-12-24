# Åbn menuen, når llmadmin logger ind på konsollen eller med SSH. «Afslut» giver en almindelig kommandolinje.
if [ "$(id -un)" = llmadmin ] && [ -t 0 ] && [ -t 1 ] && [ -x /usr/local/sbin/llm-menu ]; then
  sudo /usr/local/sbin/llm-menu || true
  echo "Åbn menuen igen med: sudo llm-menu"
fi
