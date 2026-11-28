# Shared Ghidra classpath for the installer and overlay builder.
_ghidra_p1me_installed_classpath() {
  local dependency classpath=
  for dependency in "$1"/Ghidra/{Framework,Features,Processors}/*/lib/*.jar; do
    [[ -f "$dependency" ]] || continue
    classpath="${classpath:+$classpath:}$dependency"
  done
  printf '%s\n' "$classpath"
}
