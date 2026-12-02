{
  description = "Nix flake for the system monitor API";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  outputs =
    { self, nixpkgs }:
    let
      system = "x86_64-linux";
      pkgs = import nixpkgs { inherit system; };
      python = pkgs.python3.withPackages (pythonPackages: [ pythonPackages.psutil ]);
      app = pkgs.writeShellApplication {
        name = "system-monitor-api";
        runtimeInputs = [ python ];
        text = ''
          exec python3 ${./system-monitor.py} "$@"
        '';
      };
    in
    {
      packages.${system}.default = app;
      apps.${system}.default = {
        type = "app";
        program = "${app}/bin/system-monitor-api";
      };
      devShells.${system}.default = pkgs.mkShell {
        packages = [ python ];
      };
    };
}
