"""Starter core ontology (axioms). Built with Owlready2 like ontocheck's build_ontology.py."""

from pathlib import Path

from owlready2 import AllDisjoint, DataProperty, FunctionalProperty, ObjectProperty, Thing, World

ONTO_IRI = "http://ontomem.local/core"


def build_core(path: Path) -> str:
    onto = World().get_ontology(ONTO_IRI)
    with onto:

        class Person(Thing):
            pass

        class Organization(Thing):
            pass

        class Project(Thing):
            pass

        class Tool(Thing):
            pass

        AllDisjoint([Person, Organization, Project, Tool])

        class employer(ObjectProperty, FunctionalProperty):
            domain = [Person]
            range = [Organization]

        class primaryLanguage(DataProperty, FunctionalProperty):
            domain = [Person]
            range = [str]

        class worksOn(ObjectProperty):
            domain = [Person]
            range = [Project]

        class uses(ObjectProperty):
            domain = [Person]
            range = [Tool]

        # Not a FunctionalProperty on purpose: only the reasoner (HermiT) enforces this, so it only fires
        # when individuals are asserted distinct. ontocheck's own pre-check never sees it.
        class hasLead(ObjectProperty):
            domain = [Project]
            range = [Person]

        Project.is_a.append(hasLead.max(1, Person))

    onto.save(file=str(path), format="rdfxml")
    return str(path)
