# Appairage : relier deux ordinateurs

L'appairage crée la confiance entre deux ordinateurs. Il se fait avec un **code à 6 chiffres**, sans mot de passe ni clé à copier.

## Dans l'application DFR

1. Sur l'ordinateur **A** : **Appareils → Ajouter un appareil**. DFR affiche un code à 6 chiffres.
2. Sur l'ordinateur **B** : **Appareils → Ajouter un appareil**, choisissez A dans la liste (ou saisissez son adresse),
   puis tapez le code affiché sur A.
3. Les deux écrans indiquent que l'appareil est relié. Le dossier `~/DFR` se synchronise.

Règles du code : valable **5 minutes**, **5 essais** au plus, **une seule utilisation**. Après cela, demandez un nouveau code.
Le code est le secret partagé : il n'a pas à être comparé, il doit être **saisi**. Ne le communiquez qu'à la personne
qui installe l'autre ordinateur.

## En ligne de commande (équivalent)

```bash
dfr-ctl pair-start                      # sur A : affiche le code
dfr-ctl discover                        # sur B : cherche les appareils du réseau
dfr-ctl pair-join HÔTE CODE             # sur B : se relie à A
dfr-ctl revoke ID_PAIR                  # retirer un appareil
```

## Réseau

DFR utilise le port TCP **7420** (synchronisation, TLS 1.3) et **7421** (appairage) entre les ordinateurs. DFR ne
modifie **jamais** le pare-feu : s'il en existe un, ouvrez ces ports sur le réseau local (`dfr-ctl firewall HÔTE` teste la
joignabilité). La découverte automatique utilise le multicast local ; si elle ne trouve rien, saisissez l'adresse.

## Limites

SPAKE2 est implémenté en Python pur et n'a **pas été audité** par un tiers : à faire relire avant diffusion large.
Un appareil qui envoie du bruit sur le port d'appairage peut consommer les 5 essais (blocage de 5 minutes au plus).
La découverte multicast n'a été testée qu'en boucle locale.
